"""Public API, contract v1 (/api/v1). Every route requires an API key with the scope shown;
quotas are enforced per client and usage is recorded (app.api.keys).

Figures come from the Financial Engine (printed statement lines, VERIFIED when accounting
identities hold; ratios on VERIFIED operands only). Documentary answers cite their passages or
abstain; the language model only writes explanations and never supplies a figure.

/api/v1/rag/query and /api/v1/financial/analyze keep the exact v1 wire format consumed by
BoursaMind Platform (request_id, evidence_status, result, duration_ms, quota_consumed).
"""
import asyncio
import json
from time import perf_counter
from typing import Literal
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from app import llm
from app.api.schemas import FinancialInput, Question, RagQuery, ReportRequest, SearchRequest
from app.api.security import require
from app.config import REQUEST_TIMEOUT
from app.engine.client_inputs import calculate_financials
from app.ingestion.collector_sync import MODEL as EMBEDDING_MODEL
from app.retrieval.corpus import known_issuers
from app import services

router = APIRouter(prefix="/api/v1")
Scope = Literal["standalone", "consolidated"]
Period = Query(..., pattern=r"^20\d{2}(-\d{2}-\d{2})?$", description="Year (2025) or closing date (2025-12-31)")
OptionalPeriod = Query(None, pattern=r"^20\d{2}(-\d{2}-\d{2})?$", description="Default: latest closing")


def issuer(code: str) -> str:
    try:
        return services.issuer_code(code)
    except services.UnknownIssuer:
        raise HTTPException(404, f"Unknown issuer {code.upper()[:40]}; see /api/v1/issuers") from None


async def offload(function, *args):
    try:
        return await run_in_threadpool(function, *args)
    except FileNotFoundError:
        raise HTTPException(503, "Corpus or financial store not available") from None
    except (TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(503, f"Corpus or embedding service unavailable: {type(exc).__name__}") from None


async def bounded(coroutine):
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            return await coroutine
    except TimeoutError:
        raise HTTPException(504, "Request timed out") from None


# --- Questions, documentary search ---------------------------------------------------------

@router.post("/answer", tags=["Questions"], summary="Question answering: engine figures, else cited passages",
             dependencies=[Depends(require("rag:query", model=True))])
async def answer(body: Question):
    codes = [issuer(code) for code in body.issuers] if body.issuers is not None else None
    years = set(body.years) if body.years is not None else None
    try:
        return await bounded(services.corpus().answer(body.question, max(body.limit, 6), codes, years))
    except FileNotFoundError:
        raise HTTPException(503, "Corpus not available") from None
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"Embedding service unavailable: {type(exc).__name__}") from None


@router.post("/search", tags=["Questions"], summary="Documentary search (issuer/period filters, reranked)",
             dependencies=[Depends(require("search:read"))])
async def search(body: SearchRequest):
    codes = [issuer(code) for code in body.issuers] if body.issuers is not None else None
    hits = await offload(services.corpus().search, body.question, body.limit, codes,
                         set(body.years) if body.years is not None else None, body.prose)
    return {"count": len(hits), "hits": hits}


@router.get("/documents", tags=["Corpus"], summary="Published documents of an issuer and/or period",
            dependencies=[Depends(require("search:read"))])
async def documents(issuer_code: str | None = Query(None, alias="issuer", max_length=40),
                    year: int | None = Query(None, ge=2000, le=2100),
                    kind: str | None = Query(None, max_length=10), limit: int = Query(50, ge=1, le=500)):
    code = issuer(issuer_code) if issuer_code else None
    found = await offload(services.corpus().documents, code, year, kind)
    return {"count": len(found), "documents": found[:limit]}


@router.get("/issuers", tags=["Corpus"], summary="Registered issuers (name, sector)",
            dependencies=[Depends(require("search:read"))])
async def issuers():
    return known_issuers()


# --- Financial intelligence ------------------------------------------------------------------

@router.get("/financials/coverage", tags=["Financials"], summary="Coverage by sector, issuer, period, scope",
            dependencies=[Depends(require("financial:read"))])
async def coverage():
    return await offload(services.financials().coverage)


@router.get("/financials/compare", tags=["Financials"], summary="Compare issuers on one closing and scope",
            dependencies=[Depends(require("financial:read"))])
async def compare(issuers: list[str] = Query(..., max_length=20, description="Repeat: issuers=BIAT&issuers=STB"),
                  period: str = Period, scope: Scope = "standalone"):
    return await offload(services.financials().compare, [issuer(code) for code in issuers], period, scope)


@router.get("/financials/search", tags=["Financials"], summary="Printed statement lines matching a label",
            dependencies=[Depends(require("financial:read"))])
async def search_lines(q: str = Query(..., min_length=2, max_length=200),
                       issuer_code: str | None = Query(None, alias="issuer", max_length=40),
                       period: str | None = Query(None, pattern=r"^20\d{2}"),
                       sector: str | None = Query(None, max_length=40), limit: int = Query(50, ge=1, le=500)):
    code = issuer(issuer_code) if issuer_code else None
    lines = await offload(services.financials().search_lines, q, code, period, sector, limit)
    return {"count": len(lines), "lines": lines}


@router.get("/financials/inconsistencies", tags=["Financials"],
            summary="Disagreements between documents and failed accounting identities",
            dependencies=[Depends(require("financial:read"))])
async def inconsistencies(issuer_code: str | None = Query(None, alias="issuer", max_length=40),
                          severity: Literal["conflict", "discrepancy"] | None = None):
    code = issuer(issuer_code) if issuer_code else None
    return await offload(services.financials().inconsistencies, code, severity)


@router.get("/financials/{code}", tags=["Financials"], summary="Indicators and ratios of an issuer for one closing",
            dependencies=[Depends(require("financial:read"))])
async def profile(code: str, period: str | None = OptionalPeriod, scope: Scope = "standalone"):
    return await offload(services.financials().profile, issuer(code), period, scope)


@router.get("/financials/{code}/history", tags=["Financials"], summary="Indicator history with year-on-year change",
            dependencies=[Depends(require("financial:read"))])
async def history(code: str, scope: Scope = "standalone",
                  metric: list[str] | None = Query(None, max_length=50, description="Repeat to select indicators")):
    return await offload(services.financials().history, issuer(code), scope, metric)


@router.get("/financials/{code}/statements", tags=["Financials"], summary="Every printed statement line of a closing",
            dependencies=[Depends(require("financial:read"))])
async def statements(code: str, period: str | None = OptionalPeriod, scope: Scope = "standalone"):
    return await offload(services.financials().statements, issuer(code), period, scope)


@router.get("/sectors/{sector}", tags=["Financials"], summary="Sector distribution and ranking of ratios and totals",
            dependencies=[Depends(require("financial:read"))])
async def sector_analysis(sector: str, period: str = Period, scope: Scope = "standalone"):
    result = await offload(services.financials().sector_analysis, sector.lower()[:40], period, scope)
    if result["status"] == "no_data" and "members" not in result:
        raise HTTPException(404, "Unknown sector; see /api/v1/financials/coverage")
    return result


@router.post("/reports/analyze", tags=["Financials"],
             summary="Annual report analysis: figures, peer position, documentary highlights",
             dependencies=[Depends(require("reports:generate", model=True))])
async def analyze_report(body: ReportRequest):
    return await bounded(services.analyze_report(issuer(body.issuer), body.year, body.scope, offload))


# --- Corpus state ------------------------------------------------------------------------------

@router.get("/stats", tags=["Corpus"], summary="Documents by status, kind and issuer; passage count",
            dependencies=[Depends(require("status:read"))])
async def stats():
    return await offload(services.corpus().stats)


@router.get("/status", tags=["Corpus"], summary="Synchronisation state (checkpoint, reconcile, waits)",
            dependencies=[Depends(require("status:read"))])
async def status():
    state = await offload(services.corpus().status)
    try:
        built = (await offload(services.financials().coverage))["built_at"]
    except HTTPException:
        built = None
    return state | {"financials_built_at": built, "embedding_model": EMBEDDING_MODEL,
                    "generation": {"enabled": llm.ENABLED, "model": llm.MODEL if llm.ENABLED else None}}


# --- Contract v1 compatibility (BoursaMind Platform) --------------------------------------------

def v1(request: Request, started, evidence_status, result):
    return {"request_id": request.state.usage["request_id"], "evidence_status": evidence_status,
            "result": result, "duration_ms": round((perf_counter() - started) * 1000), "quota_consumed": True}


def _filename(url):
    return unquote(urlsplit(url or "").path.rsplit("/", 1)[-1]) or None


ENGINE_LIMITATION = ("Chiffres lus par le moteur financier BoursaMind sur les lignes imprimées des états "
                     "financiers (VERIFIED lorsque les identités comptables sont respectées) ; aucun chiffre "
                     "n'est produit par un modèle de langage. Le contrat v1 ne transporte pas les coordonnées "
                     "des cellules : la preuve structurée est servie par /api/v1/answer.")
DOCUMENT_LIMITATION = ("Réponse rédigée à partir des seuls extraits cités ; un nombre absent des extraits "
                       "annule la rédaction.")
CONTEXT_LIMITATION = ("Aucune rédaction vérifiable : les extraits les plus pertinents sont fournis tels quels.")


def rag_v1(answer):
    """Map an /answer result to the v1 RagResult. Engine figures are not labelled
    verified_calculation: v1 requires cell bounding boxes that Collector text does not carry."""
    status = answer.get("status")
    if status == "computed_answer":
        sources = [{"filename": _filename(c["source"]), "url": c["source"], "issuer": c["issuer"],
                    "document": c["document"], "version": c["version"], "page": c["page"],
                    "status": c["status"], "excerpt": c["text"]} for c in answer["citations"]]
        limitations = [f"{m['issuer']} {m['indicator']}: {m['reason']}" for m in answer.get("missing", [])]
        result = {"answer": answer["answer"], "model": "boursamind-financial-engine", "sources": sources,
                  "limitation": ENGINE_LIMITATION, "status": "partial" if limitations else "available"}
        if limitations:
            result["limitations"] = limitations
        return "ai_interpretation_of_document_excerpts", result
    if status in {"grounded_answer", "documentary_context"} and answer.get("citations"):
        sources = [{"filename": _filename(c["source"]), "url": c["source"], "issuer": c.get("issuer"),
                    "document": c["document"], "version": c["version"], "page": c.get("page"),
                    "title": c.get("title"), "excerpt": c["text"]} for c in answer["citations"]]
        grounded = status == "grounded_answer"
        return "ai_interpretation_of_document_excerpts", {
            "answer": answer["answer"] if grounded else "Extraits documentaires pertinents (aucune rédaction vérifiable).",
            "model": answer.get("model") or "extractive", "sources": sources,
            "limitation": DOCUMENT_LIMITATION if grounded else CONTEXT_LIMITATION,
            "status": "available" if grounded else "partial"}
    return "unavailable", None


@router.post("/rag/query", tags=["Contract v1"], summary="Platform v1 question answering (wire format v1)")
async def rag_query(request: Request, body: RagQuery, _=Depends(require("rag:query", model=True))):
    started = perf_counter()
    try:
        answer = await bounded(services.corpus().answer(body.question))
    except FileNotFoundError:
        raise HTTPException(503, "Corpus not available") from None
    except httpx.HTTPError:
        raise HTTPException(503, "Requested service is unavailable") from None
    evidence, result = rag_v1(answer)
    return v1(request, started, evidence, result)


@router.post("/financial/analyze", tags=["Contract v1"], summary="Deterministic metrics on client-supplied figures")
async def financial_analyze(request: Request, body: FinancialInput, _=Depends(require("financial:analyze"))):
    started = perf_counter()
    calculated = calculate_financials(body).model_dump(mode="json")
    json.dumps(calculated, allow_nan=False)  # never record a success with a non-finite value
    return v1(request, started, "unverified_client_inputs", calculated)
