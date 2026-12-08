"""Catalog metadata and validation revisions for immutable financial snapshots."""
from collections import Counter

from .financial_validation import validate


def metadata(snapshot):
    return {field: getattr(snapshot, field) for field in
            ("document_id", "document_hash", "company", "company_name")}


def review_reason(observation):
    if observation.scope == "unknown":
        return "unknown_scope"
    if not observation.scale or (observation.unit != "shares" and not observation.currency):
        return "unknown_unit_or_currency"
    if observation.status == "REJECTED":
        return "conflict_or_failed_reconciliation"
    if observation.statement == "notes":
        return "note_requires_corroboration"
    if observation.metric.startswith("line:"):
        return "unmapped_or_unreconciled_detail"
    return "no_completed_reconciliation"


def diagnostics(snapshot):
    counts = Counter((obs.statement, review_reason(obs)) for obs in snapshot.observations
                     if obs.status != "VERIFIED")
    return {
        "counts": dict(Counter(obs.status for obs in snapshot.observations)),
        "review": [{"statement": statement, "reason": reason, "count": count}
                   for (statement, reason), count in sorted(counts.items())],
        "check_outcomes": dict(Counter(check.outcome for check in snapshot.checks)),
        "page_warnings": [{"pdf_page": page.page, "warnings": page.warnings}
                          for page in snapshot.pages if page.warnings],
    }


def revise(snapshot):
    observations, checks = validate(snapshot.observations)
    return snapshot.model_copy(update={"observations": observations, "checks": checks})
