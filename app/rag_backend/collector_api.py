"""Collector corpus endpoints of the BoursaMind AI API (read-only consumers of the sync root).

Collector Pro collects; this API reads the synchronised corpus and the financial figures derived
from it for every sector (banks, insurers, leasing, listed companies): indicators, ratios, history,
comparisons, sector distributions, every printed statement line and the inconsistencies found.
Figures come from printed statements (VERIFIED when accounting identities hold);
answers cite their passages or abstain.
"""

from functools import lru_cache
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.config import COLLECTOR_ROOT
from app.ingestion.collector_financials import Financials

from .collector_rag import CollectorCorpus, grounded_answer, known_issuers
from .issuers import ISSUERS, display_name

router = APIRouter(prefix="/ai/collector", tags=["Collector corpus"])
Scope = Literal["standalone", "consolidated"]
Period = Query(..., pattern=r"^20\d{2}(-\d{2}-\d{2})?$", description="Year (2025) or closing date (2025-12-31)")
OptionalPeriod = Query(None, pattern=r"^20\d{2}(-\d{2}-\d{2})?$", description="Default: latest closing")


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
    return Financials(COLLECTOR_ROOT / "collector_financials.sqlite")


def issuer_code(code):
    """A registered issuer, or an unregistered one known by its statements' file-name stem."""
    code = code.upper()
    if code in ISSUERS:
        return code
    try:
        if financials().sector_of(code) != "unknown":
            return code
    except FileNotFoundError:
        pass
    raise HTTPException(404, f"Unknown issuer {code}; see /ai/collector/issuers and /ai/collector/financials/coverage")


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


@router.get("/financials/coverage", summary="Financial coverage by sector, issuer, period and scope")
async def coverage():
    return await offload(financials().coverage)


@router.get("/financials/compare", summary="Compare issuers (any sector) on one closing and scope")
async def compare(issuers: list[str] = Query(..., description="Repeat: issuers=BIAT&issuers=SFBT"),
                  period: str = Period, scope: Scope = "standalone"):
    codes = [issuer_code(code) for code in issuers]
    return await offload(financials().compare, codes, period, scope)


@router.get("/financials/search", summary="Financial search: printed statement lines by label")
async def search_lines(q: str = Query(..., min_length=2, max_length=200), issuer: str | None = None,
                       period: str | None = Query(None, pattern=r"^20\d{2}"), sector: str | None = None,
                       limit: int = Query(50, ge=1, le=500)):
    code = issuer_code(issuer) if issuer else None
    lines = await offload(financials().search_lines, q, code, period, sector, limit)
    return {"count": len(lines), "lines": lines}


@router.get("/financials/inconsistencies", summary="Disagreements between documents and failed identities")
async def inconsistencies(issuer: str | None = None, severity: Literal["conflict", "discrepancy"] | None = None):
    code = issuer_code(issuer) if issuer else None
    return await offload(financials().inconsistencies, code, severity)


@router.get("/financials/{issuer}", summary="Indicators and ratios of one issuer for one closing")
async def issuer_financials(issuer: str, period: str | None = OptionalPeriod, scope: Scope = "standalone"):
    return await offload(financials().profile, issuer_code(issuer), period, scope)


@router.get("/financials/{issuer}/history", summary="History of every indicator with year-on-year change")
async def history(issuer: str, scope: Scope = "standalone",
                  metric: list[str] | None = Query(None, description="Repeat to select indicators")):
    return await offload(financials().history, issuer_code(issuer), scope, metric)


@router.get("/financials/{issuer}/statements", summary="Every printed statement line of one closing")
async def statements(issuer: str, period: str | None = OptionalPeriod, scope: Scope = "standalone"):
    return await offload(financials().statements, issuer_code(issuer), period, scope)


@router.get("/sectors/{sector}", summary="Sector analysis: distribution and ranking of ratios and totals")
async def sector_analysis(sector: str, period: str = Period, scope: Scope = "standalone"):
    """Sectors: those of /ai/collector/financials/coverage (bank, insurance, leasing, industry...)."""
    result = await offload(financials().sector_analysis, sector.lower(), period, scope)
    if result["status"] == "no_data" and "members" not in result:
        raise HTTPException(404, f"Unknown sector {sector}; see /ai/collector/financials/coverage")
    return result


@router.post("/reports/analyze", summary="Annual report analysis: figures, peer position, documentary highlights")
async def analyze_report(request: ReportRequest):
    code = issuer_code(request.issuer)
    store, reader = financials(), corpus()
    profile = await offload(store.profile, code, str(request.year), request.scope)
    peers = None
    if profile["status"] == "ok":
        analysis = await offload(store.sector_analysis, profile["sector"], profile["period"], request.scope)
        peers = {name: {"value": profile["ratios"][name]["value"], "sector_median": spread["median"],
                        "q1": spread["q1"], "q3": spread["q3"], "peers": spread["count"],
                        "rank": next(i for i, (who, _) in enumerate(spread["ranking"], 1) if who == code),
                        "status": profile["ratios"][name]["status"]}
                 for name, spread in analysis.get("ratios", {}).items()
                 if name in profile["ratios"] and spread["count"] >= 3
                 and any(who == code for who, _ in spread["ranking"])}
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
