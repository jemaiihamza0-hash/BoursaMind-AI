"""Local financial statement API. The configured PDF directory is the allowlist."""
from collections import Counter
from pathlib import Path
import hashlib
import sqlite3
import threading
from time import perf_counter
from typing import Annotated, Literal
from datetime import date

from fastapi import APIRouter, HTTPException, Path as ApiPath, Query
from pymupdf import FileDataError
from starlette.concurrency import run_in_threadpool

from . import rag
from .financial_catalog import diagnostics, metadata, revise
from .financial_extraction import MAX_BYTES, extract, fingerprint
from .financial_models import (
    Extraction, ExtractionResponse, ExtractRequest, FinancialLookup, Observation, Report, ReportRequest,
    Selection, StructuredSWOT, ValidationResponse,
)
from .financial_reporting import make_report
from .financial_metrics import contract_metrics_for, resolve_observations
from app.config import DOCUMENT_DIR
from .financial_planning import plan_analysis
from .financial_explanation import explain_report
from .financial_authority import authoritative_version, configured_corrections
from .financial_contract_evidence import admitted_facts
from .market_reasoning import explain_market, market_answer, market_question
from .schemas import ChatInput
from .financial_learning import Feedback, LearningStore
from .financial_store import DB_PATH, FinancialStore
from .financial_validation import RULESET, validate

router = APIRouter(prefix="/ai/financial", tags=["Financial statements"])
store = FinancialStore(DB_PATH)
extraction_slot = threading.BoundedSemaphore(1)


def report_facts(request):
    return admitted_facts(store, DOCUMENT_DIR, company=request.company, period=request.period,
                          scope=request.scope, document_hash=request.document_hash,
                          corrections=configured_corrections())


def authorized_pdf(document_id: str) -> Path:
    root = rag.DOC_DIR.resolve()
    candidate = root / document_id
    if not candidate.is_file() or candidate.resolve().parent != root:
        raise HTTPException(404, "Document ID is absent from the authorized local catalog")
    return candidate


@router.post("/extract", response_model=ExtractionResponse)
def extract_document(request: ExtractRequest):
    path = authorized_pdf(request.document_id)
    if not extraction_slot.acquire(blocking=False):
        raise HTTPException(429, "Another financial extraction is running")
    try:
        with path.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "PDF exceeds 50 MiB")
        digest = fingerprint(data)
        snapshot = store.by_hash(digest)
        duplicate = snapshot is not None
        if snapshot is None:
            snapshot, duplicate = store.save(extract(data, request, digest))
        if snapshot.company != request.company.upper() or snapshot.company_name != request.company_name:
            raise HTTPException(409, {"code": "registration_conflict", "registered": metadata(snapshot)})
        return ExtractionResponse(duplicate=duplicate, extraction=snapshot)
    except (FileDataError, ValueError) as exc:
        raise HTTPException(422, "Invalid or unsupported PDF") from exc
    except OSError as exc:
        raise HTTPException(404, "Document is no longer readable") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "Financial store unavailable") from exc
    finally:
        extraction_slot.release()


def selected(company: str, document_hash: str | None) -> Extraction:
    try:
        snapshot = store.select(company, document_hash)
    except sqlite3.Error as exc:
        raise HTTPException(503, "Financial store unavailable") from exc
    if snapshot is None:
        raise HTTPException(404, "No financial extraction for this company and version")
    return snapshot


def report_snapshot(request: ReportRequest) -> Extraction:
    snapshot = selected(request.company, request.document_hash)
    if request.document_hash:
        return snapshot
    versions = store.versions(request.company)
    if len(versions) < 2:
        return snapshot
    authority = authoritative_version(versions, request, configured_corrections())
    if authority is not None:
        return authority
    rows = [obs for version in versions for obs in revise(version).observations]
    _, conflicts = resolve_observations(rows, request)
    relevant = {key: values for key, values in conflicts.items() if key[0] <= request.period}
    if relevant:
        raise HTTPException(409, {"code": "unresolved_financial_conflict", "conflicts": [
            {"period": str(period), "metric": metric,
             "observations": [row.model_dump(mode="json") for row in values]}
            for (period, metric), values in relevant.items()]})
    # An unpinned request must have a unique version covering its target date.
    eligible = [version for version in versions if any(
        obs.period == request.period and obs.scope == request.scope and obs.status == "VERIFIED"
        for obs in version.observations)]
    if len(eligible) != 1:
        raise HTTPException(409, {"code": "financial_version_selection_required",
                                  "document_hashes": [version.document_hash for version in versions]})
    return eligible[0]


@router.get("/statements/{company}", response_model=Extraction)
def statements(
    company: Annotated[str, ApiPath(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")],
    document_hash: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
):
    return selected(company, document_hash)


@router.post("/validate", response_model=ValidationResponse)
def validate_document(request: Selection):
    snapshot = selected(request.company, request.document_hash)
    start = perf_counter()
    observations, checks = validate(snapshot.observations)
    return ValidationResponse(checks=checks, counts=dict(Counter(obs.status for obs in observations)),
                              validation_ms=round((perf_counter() - start) * 1000, 2))


@router.post("/report", response_model=Report)
async def report(request: ReportRequest):
    snapshot = await run_in_threadpool(report_snapshot, request)
    return await recorded_report(snapshot, request)


@router.post("/swot", response_model=StructuredSWOT)
async def swot(request: ReportRequest):
    snapshot = await run_in_threadpool(report_snapshot, request)
    return await recorded_report(snapshot, request, swot=True)


@router.get("/compare")
def compare(
    left: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")],
    right: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")],
    period: date,
    scope: Literal["standalone", "consolidated"],
):
    if left.upper() == right.upper() or period.year < 1900:
        raise HTTPException(422, "Choose distinct issuers and a reporting period from 1900 onward")
    issuers, ratios = {}, {}
    for company in (left.upper(), right.upper()):
        request = ReportRequest(company=company, period=period, scope=scope)
        report_snapshot(request)
        observations = report_facts(request)
        values, _ = resolve_observations(observations, request)
        issuers[company] = values
        metrics, _, _ = contract_metrics_for(store, DOCUMENT_DIR, request, corrections=configured_corrections())
        ratios[company] = {item.name: item for item in metrics}
    rows = {}
    for metric in ("revenue", "net_income", "assets", "current_assets", "current_liabilities",
                   "financial_debt", "operating_cash_flow"):
        facts = {company: values.get((period, metric)) for company, values in issuers.items()}
        rows[metric] = {"facts": facts, "matched": all(
            row and row.currency == "TND" and row.unit == "money" for row in facts.values()
        ) and len({row.statement for row in facts.values() if row}) == 1}
    comparisons = {name: {company: metrics.get(name) for company, metrics in ratios.items()}
                   for name in ("net_profit_margin_pct", "current_ratio", "debt_to_equity")}
    return {"period": period, "scope": scope, "metrics": rows, "ratios": comparisons,
            "limitations": ["Differences in industry and accounting policies require review before ranking issuers."]}


@router.post("/reason")
async def reason(question: ChatInput, ai: bool = False, explain: bool = False):
    """Trusted-local analysis. Authenticated client routes keep their own evidence boundaries."""
    from .semantic_evidence import contract_answer

    valuation = await contract_answer(question.question, store, market_only=True)
    if valuation is not None:
        return valuation
    if market_question(question.question):
        answer = await run_in_threadpool(lambda: market_answer(question.question, store.issuers()))
        return await explain_market(answer, question.question) if ai or explain else answer
    plan = await run_in_threadpool(lambda: plan_analysis(question.question, store.issuers(), store.versions))
    if plan.status != "answered":
        messages = {
            "clarify_issuer": ("Specify the issuer.", "Précisez la société."),
            "clarify_scope": ("Specify standalone or consolidated statements.",
                              "Précisez le périmètre individuel ou consolidé."),
            "clarify_period": ("Specify one reporting date.", "Précisez une seule date de clôture."),
            "insufficient_evidence": ("No comparable verified statements were found.",
                                      "Aucun état financier comparable et vérifié n’a été trouvé."),
            "unsupported": ("This request exceeds the available financial evidence.",
                            "Les données financières disponibles ne permettent pas cette analyse."),
        }
        return {"plan": plan, "message": messages[plan.status][plan.language == "fr"]}
    if plan.tool == "compare":
        result = await run_in_threadpool(compare, *plan.issuers, plan.period, plan.scope)
        if plan.metrics:
            available = result["metrics"] | result["ratios"]
            return {"plan": plan, "result": result, "focus": {
                "comparison": {name: available[name] for name in plan.metrics if name in available},
                "unavailable": [name for name in plan.metrics if name not in available],
            }}
    else:
        request = ReportRequest(company=plan.issuers[0], period=plan.period, scope=plan.scope,
                                question=question.question[:1000], ai=ai and not explain)
        snapshot = await run_in_threadpool(report_snapshot, request)
        result = await recorded_report(snapshot, request, swot=plan.tool == "swot")
        facts, _ = resolve_observations(await run_in_threadpool(report_facts, request), request)
        focused_metrics = [metric for metric in result.metrics if metric.name in plan.metrics]
        focused_facts = [facts[(plan.period, name)] for name in plan.metrics if (plan.period, name) in facts]
        covered = {metric.name for metric in focused_metrics} | {obs.metric for obs in focused_facts}
        focused = {"metrics": focused_metrics, "facts": focused_facts,
                   "unavailable": [name for name in plan.metrics if name not in covered]}
        if explain:
            return {"plan": plan, "result": result, "focus": focused,
                    "explanation": await explain_report(result, plan.language, question.question[:1000], plan.metrics)}
        return {"plan": plan, "result": result, "focus": focused}
    return {"plan": plan, "result": result}


@router.get("/documents")
def documents(offset: Annotated[int, Query(ge=0)] = 0,
              limit: Annotated[int, Query(ge=1, le=25)] = 10):
    entries = []
    for path in sorted(rag.DOC_DIR.glob("*.pdf"))[offset:offset + limit]:
        try:
            permitted = authorized_pdf(path.name)
            if permitted.stat().st_size > MAX_BYTES:
                continue
            with permitted.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            entries.append({"document_id": path.name, "document_hash": digest,
                            "registered": store.registration(digest)})
        except (OSError, HTTPException):
            continue
        except sqlite3.Error as exc:
            raise HTTPException(503, "Financial store unavailable") from exc
    return {"documents": entries}


@router.get("/diagnostics/{company}")
def extraction_diagnostics(
    company: Annotated[str, ApiPath(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")],
    document_hash: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
):
    return diagnostics(revise(selected(company, document_hash)))


@router.post("/validation-revisions")
def create_validation_revision(request: Selection):
    snapshot = selected(request.company, request.document_hash)
    try:
        return store.revision(revise(snapshot), RULESET)
    except sqlite3.Error as exc:
        raise HTTPException(503, "Financial store unavailable") from exc


async def recorded_report(snapshot, request, *, swot=False):
    calculations = await run_in_threadpool(
        contract_metrics_for, store, DOCUMENT_DIR, request, corrections=configured_corrections(),
    )
    facts = await run_in_threadpool(report_facts, request)
    result = await make_report(revise(snapshot), request, swot=swot, calculations=calculations,
                               admitted_observations=facts)
    try:
        await run_in_threadpool(LearningStore(store).record_response, result)
    except sqlite3.Error as exc:
        raise HTTPException(503, "Financial audit store unavailable") from exc
    return result


@router.post("/feedback", status_code=201)
def submit_feedback(request: Feedback):
    try:
        identity = LearningStore(store).submit(request)
    except sqlite3.Error as exc:
        raise HTTPException(503, "Financial audit store unavailable") from exc
    if identity is None:
        raise HTTPException(404, "Unknown report response")
    return {"feedback_id": identity, "status": "unreviewed"}


@router.post("/lookup", response_model=list[Observation])
def lookup(request: FinancialLookup):
    selected(request.company, request.document_hash)
    return [obs for obs in report_facts(request)
            if (request.metric is None or request.metric == obs.metric)
            and (request.value is None or request.value == obs.value)][:request.limit]
