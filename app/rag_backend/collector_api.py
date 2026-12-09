"""Collector corpus endpoints of the BoursaMind AI API (read-only consumers of the sync root).

Collector Pro collects; this API reads the synchronised corpus and the bank indicators derived
from it. Figures come from printed statements (VERIFIED when accounting identities hold);
answers cite their passages or abstain.
"""

import statistics
from functools import lru_cache
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.config import COLLECTOR_ROOT
from app.ingestion.collector_financials import BankFinancials

from .collector_rag import CollectorCorpus, grounded_answer, known_issuers
from .issuers import ISSUERS, display_name, sector

router = APIRouter(prefix="/ai/collector", tags=["Collector corpus"])
Scope = Literal["standalone", "consolidated"]
BANKS = [code for code, spec in ISSUERS.items() if spec[0] == "bank"]


class SearchRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    issuers: list[str] | None = Field(None, description="Issuer codes; default: issuers named in the question")
    years: list[int] | None = Field(None, description="Periods; default: years named in the question")
    limit: int = Field(5, ge=1, le=20)


class ReportRequest(BaseModel):
    issuer: str = Field(description="Issuer code, e.g. BIAT, STB, AMEN")
    year: int = Field(ge=2000, le=2100)
    scope: Scope = "standalone"


@lru_cache(maxsize=1)
def corpus():
    return CollectorCorpus()


def financials():
    return BankFinancials(COLLECTOR_ROOT / "collector_financials.sqlite")


def issuer_code(code):
    code = code.upper()
    if code not in ISSUERS:
        raise HTTPException(404, f"Unknown issuer {code}; see /ai/collector/issuers")
    return code


async def offload(function, *args):
    try:
        return await run_in_threadpool(function, *args)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except (TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(503, f"Collector corpus or embedding service unavailable: {type(exc).__name__}") from exc


@router.get("/status", summary="Synchronisation state (checkpoint, reconcile, documents by status)")
async def status():
    state = await offload(corpus().status)
    try:
        built = (await offload(financials().coverage))["built_at"]
    except HTTPException:
        built = None
    return state | {"financials_built_at": built}


@router.get("/stats", summary="Corpus statistics: documents by status, kind and issuer; chunk count")
async def stats():
    return await offload(corpus().stats)


@router.get("/issuers", summary="Issuers recognised in questions and document identities")
async def issuers():
    return known_issuers()


@router.get("/documents", summary="Published documents of a company and/or period")
async def documents(issuer: str | None = None, year: int | None = Query(None, ge=2000, le=2100),
                    kind: str | None = None, limit: int = Query(50, ge=1, le=500)):
    code = issuer_code(issuer) if issuer else None
    found = await offload(corpus().documents, code, year, kind)
    return {"count": len(found), "documents": found[:limit]}


@router.post("/search", summary="Documentary search (issuer and period filters, reranked, deduplicated)")
async def search(request: SearchRequest):
    codes = [issuer_code(code) for code in request.issuers] if request.issuers is not None else None
    hits = await offload(corpus().search, request.question, request.limit, codes,
                         set(request.years) if request.years is not None else None)
    return {"count": len(hits), "hits": hits}


@router.post("/answer", summary="Question answering with verified citations (Qwen, local); abstains")
async def answer(request: SearchRequest):
    codes = [issuer_code(code) for code in request.issuers] if request.issuers is not None else None
    try:
        return await corpus().answer(request.question, max(request.limit, 6), codes,
                                     set(request.years) if request.years is not None else None)
    except (TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(503, f"Local model or corpus unavailable: {type(exc).__name__}") from exc


@router.get("/banks/coverage", summary="Bank indicator coverage by issuer, period and scope")
async def coverage():
    return await offload(financials().coverage)


@router.get("/banks/compare", summary="Compare banks on one year-end and scope (compatible figures only)")
async def compare(issuers: list[str] = Query(..., description="Repeat: issuers=BIAT&issuers=STB"),
                  period: str = Query(..., pattern=r"^20\d{2}(-\d{2}-\d{2})?$"), scope: Scope = "standalone"):
    codes = [issuer_code(code) for code in issuers]
    if any(sector(code) != "bank" for code in codes):
        raise HTTPException(422, "Bank comparison covers banks only; use /ai/financial/compare for other issuers")
    return await offload(financials().compare, codes, period, scope)


@router.get("/banks/{issuer}/financials", summary="Bank metrics and ratios for one year-end")
async def bank_financials(issuer: str, period: str | None = Query(None, pattern=r"^20\d{2}(-\d{2}-\d{2})?$"),
                          scope: Scope = "standalone"):
    code = issuer_code(issuer)
    if sector(code) != "bank":
        raise HTTPException(422, f"{code} is not a bank")
    return await offload(financials().profile, code, period, scope)


@router.post("/reports/analyze", summary="Annual report analysis: figures, peer position, documentary highlights")
async def analyze_report(request: ReportRequest):
    code = issuer_code(request.issuer)
    store, reader = financials(), corpus()
    profile = await offload(store.profile, code, str(request.year), request.scope) if sector(code) == "bank" else None
    peers = None
    if profile and profile["status"] == "ok":
        comparison = await offload(store.compare, BANKS, profile["period"], request.scope)
        peers = {}
        for name in comparison["comparable_ratios"] or sorted({r for b in comparison["banks"] for r in b["ratios"]}):
            values = [b["ratios"][name]["value"] for b in comparison["banks"] if name in b["ratios"]]
            mine = profile["ratios"].get(name)
            if mine and len(values) >= 3:
                peers[name] = {"value": mine["value"], "peer_median": round(statistics.median(values), 2),
                               "peers": len(values), "status": mine["status"]}
    highlights = {}
    for theme, question in (("activity", "faits marquants et évolution de l'activité"),
                            ("strategy", "stratégie et perspectives"),
                            ("risk", "gestion des risques, créances classées et provisions")):
        highlights[theme] = await offload(reader.search, f"{display_name(code)} {request.year} {question}", 3,
                                          [code], {request.year}, True)
    narrative = None
    passages = list({hit["chunk_sha256"]: hit for hits in highlights.values() for hit in hits}.values())
    if passages:
        try:
            narrative = await grounded_answer(
                f"Résume, à partir des extraits, les faits marquants de l'activité, la stratégie et la gestion "
                f"des risques de {display_name(code)} en {request.year}.", passages, [code])
        except (TimeoutError, httpx.HTTPError):
            narrative = {"status": "model_unavailable"}
    return {"issuer": code, "name": display_name(code), "year": request.year, "scope": request.scope,
            "financials": profile, "peer_position": peers, "highlights": highlights, "narrative": narrative,
            "method": "Figures: printed statements, VERIFIED when accounting identities hold; ratios use "
                      "VERIFIED figures only. Narrative: local Qwen restricted to the cited passages; numbers "
                      "absent from them void the narrative."}
