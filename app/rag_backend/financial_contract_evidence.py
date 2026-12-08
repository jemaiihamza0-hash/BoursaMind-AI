"""Read-only adapter from saved financial snapshots to contract v1.0.0."""
from datetime import date
from hashlib import file_digest
from pathlib import Path
import re

from pydantic import BaseModel

from .financial_authority import authoritative_version
from .financial_models import (
    AccountingScope, CalculationOperand, CalculationResult, FINANCIAL_INDICATORS,
    ReportRequest, calculate_indicator,
)


class PeriodEvidence(BaseModel, frozen=True):
    """Explicit filing metadata supplied by the caller, keyed by hash/scope/end."""

    start: date
    fiscal_year: int
    basis: str
    reference: str


_BALANCE = {
    "assets", "equity", "attributable_equity", "current_assets", "current_liabilities",
    "quick_assets", "financial_debt", "cash_and_cash_equivalents",
}
_MARKET = {"market_price", "shares_outstanding", "dividend_per_share"}
_NATIVE_METHODS = {"pymupdf_table"}


class EvidenceRefusal(ValueError):
    def __init__(self, status, reason):
        super().__init__(status)
        self.status = status
        self.reason = reason


def admit_filing(store, document_dir, *, company, period, scope, corrections=(), document_hash=None):
    """Select and authenticate a filing before admitting any financial row."""
    try:
        versions = store.read_evidence_versions(company)
    except ValueError as exc:
        raise EvidenceRefusal("conflicting_sources", "conflicting_evidence") from exc
    if document_hash is not None:
        versions = [doc for doc in versions if doc.document_hash == document_hash]
    eligible = [doc for doc in versions if any(
        row.period == period and row.scope == scope and row.statement != "notes"
        for row in doc.observations)]
    if not eligible:
        if any(row.period == period for doc in versions for row in doc.observations):
            raise EvidenceRefusal("incompatible_scope", "incompatible_scope")
        raise EvidenceRefusal("missing_input", "missing_operand")
    if len(eligible) == 1:
        snapshot = eligible[0]
    else:
        request = ReportRequest(company=company.upper(), period=period, scope=scope)
        snapshot = authoritative_version(eligible, request, corrections)
        if snapshot is None or len(eligible) != 2:
            raise EvidenceRefusal("conflicting_sources", "conflicting_evidence")

    root = Path(document_dir).resolve()
    path = (root / snapshot.document_id).resolve()
    if (path.parent != root or path.name != snapshot.document_id
            or not re.fullmatch(r"[0-9a-f]{64}", snapshot.document_hash)):
        raise EvidenceRefusal("unverified_input", "unverified_evidence")
    try:
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != snapshot.document_hash:
                raise EvidenceRefusal("unverified_input", "unverified_evidence")
    except OSError as exc:
        raise EvidenceRefusal("unverified_input", "unverified_evidence") from exc
    return snapshot


def admit_observation(snapshot, row):
    from .sector_validation import VERSION

    source = row.source
    if (row.status != "VERIFIED" or row.company.upper() != snapshot.company.upper()
            or row.statement == "notes" or row.insurance_basis is not None
            or source.document_hash != snapshot.document_hash or source.filename != snapshot.document_id
            or not any(item.page == source.page for item in snapshot.pages)
            or not source.raw_cell.strip() or source.method not in _NATIVE_METHODS
            or not (source.bbox[0] < source.bbox[2] and source.bbox[1] < source.bbox[3])):
        raise EvidenceRefusal("unverified_input", "unverified_evidence")
    if any(check.rule.startswith(VERSION + ":") and check.outcome == "fail" and any(
            (item.document_hash, item.page, item.bbox) == (source.document_hash, source.page, source.bbox)
            for item in check.evidence) for check in snapshot.checks):
        raise EvidenceRefusal("unverified_input", "unverified_evidence")
    if row.scale not in {1, 1000, 1000000} or (row.unit != "money" and row.scale != 1):
        raise EvidenceRefusal("invalid_input", "unknown_scale")
    if not row.value.is_finite():
        raise EvidenceRefusal("invalid_input", "invalid_operand")
    if row.unit != "shares" and row.currency is None:
        raise EvidenceRefusal("incompatible_currency", "incompatible_currency")
    if row.scope == "consolidated" and row.metric == "equity":
        raise EvidenceRefusal("incompatible_scope", "incompatible_scope")


def admitted_facts(store, document_dir, *, company, period, scope, corrections=(),
                   document_hash=None, allowed_hashes=None):
    """Return reported facts (no inferred dates or arithmetic), excluding conflicts."""
    from .financial_metrics import resolve_observations

    try:
        snapshot = admit_filing(store, document_dir, company=company, period=period,
                                scope=scope, corrections=corrections, document_hash=document_hash)
    except EvidenceRefusal:
        return []
    if allowed_hashes is not None and snapshot.document_hash not in allowed_hashes:
        return []
    request = ReportRequest(company=company, period=period, scope=scope)
    candidates = [row for row in snapshot.observations if row.period == period and row.scope == scope]
    values, _ = resolve_observations(candidates, request)
    admitted = []
    for row in values.values():
        try:
            for candidate in candidates:
                if (candidate.metric == row.metric and candidate.status == "VERIFIED"
                        and candidate.statement != "notes"):
                    admit_observation(snapshot, candidate)
        except EvidenceRefusal:
            continue
        admitted.append(row)
    return admitted


def select_contract_evidence(store, document_dir, *, company, period, scope: AccountingScope,
                             metric_id, periods=None, corrections=(), document_hash=None):
    """Select one authoritative filing and pass admissible operands to v1.0.0."""
    definition = FINANCIAL_INDICATORS[metric_id]
    periods = periods or {}
    operands = []

    def refused(status, reason):
        return CalculationResult(
            metric_id=metric_id, formula_version=definition.formula_version,
            status=status, unavailable_reason=reason, unit=definition.result_unit,
            period=period, scope=scope, operands=tuple(operands),
            sources=tuple(row.source for row in operands if row.source is not None),
        )

    try:
        snapshot = admit_filing(store, document_dir, company=company, period=period,
                                scope=scope, corrections=corrections, document_hash=document_hash)
    except EvidenceRefusal as error:
        return refused(error.status, error.reason)

    current = periods.get((snapshot.document_hash, scope, period))
    for spec in definition.operands:
        if spec.name in _MARKET:
            return refused("insufficient_market_data", "incomplete_market_coverage")
        base, _, suffix = spec.name.rpartition("_")
        relative = suffix in {"open", "prior", "close"}
        key = base if relative else spec.name
        if key == "attributable_equity":
            key = "parent_equity" if scope == "consolidated" else "equity"
        statement = "balance_sheet" if key in _BALANCE or key == "parent_equity" else (
            "cash_flow" if key in {"operating_cash_flow", "capital_expenditure"} else "income_statement")
        candidates = [row for row in snapshot.observations if row.metric == key and row.statement == statement]
        prior = relative and suffix in {"open", "prior"}
        if not candidates:
            return refused("missing_input", "missing_operand")
        if (prior or statement != "balance_sheet") and (
                current is None or not current.basis.strip() or not current.reference.strip()
                or current.start > period):
            return refused("incompatible_period", "incompatible_period")
        matches = [row for row in candidates if
                   ((current.start - row.period).days == 1 if prior else row.period == period)]
        if not matches:
            return refused("missing_input", "missing_operand")
        scoped = [row for row in matches if row.scope == scope and row.company.upper() == company.upper()]
        if not scoped:
            return refused("incompatible_scope", "incompatible_scope")
        verified = [row for row in scoped if row.status == "VERIFIED"]
        if not verified:
            return refused("unverified_input", "unverified_evidence")
        for row in verified:
            try:
                admit_observation(snapshot, row)
            except EvidenceRefusal as error:
                return refused(error.status, error.reason)
            if row.unit != spec.unit:
                return refused("invalid_input", "incompatible_unit")
            metadata = periods.get((snapshot.document_hash, scope, row.period))
            if suffix == "prior" and (
                    metadata is None or not metadata.reference.strip() or metadata.basis != current.basis):
                return refused("incompatible_period", "incompatible_period")
            if prior and metadata is not None and metadata.basis != current.basis:
                return refused("incompatible_period", "incompatible_period")
            try:
                operands.append(CalculationOperand(
                    name=spec.name, unit=row.unit, company=row.company, scope=scope,
                    # Without explicit metadata this is a calendar label for a stock at its recorded date.
                    fiscal_year=metadata.fiscal_year if metadata else row.period.year,
                    period_start=metadata.start if metadata and statement != "balance_sheet" else None,
                    period_end=row.period, value=row.value, scale=1, currency=row.currency,
                    status=row.status, source=row.source, publication_date=row.publication_date,
                    data_version=snapshot.document_hash,
                ))
            except ValueError:
                return refused("invalid_input", "invalid_operand")
    return calculate_indicator(metric_id, operands, period=period, scope=scope)
