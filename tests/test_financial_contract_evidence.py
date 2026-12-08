import shutil
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.rag_backend.financial_contract_evidence import select_contract_evidence
from app.rag_backend.financial_models import FINANCIAL_INDICATORS
from app.rag_backend.financial_store import FinancialStore

STORAGE = Path(__file__).resolve().parents[1] / "storage"
END = date(2024, 12, 31)


@pytest.fixture(scope="module")
def historical(tmp_path_factory):
    root = tmp_path_factory.mktemp("financial-evidence")
    source = sqlite3.connect((STORAGE / "databases/financial.db").as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(root / "snapshot.sqlite")
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    for path in (STORAGE / "documents").glob("*.pdf"):
        shutil.copy2(path, root)
    return FinancialStore(root / "snapshot.sqlite"), root


def select(historical, *, company="SIAME", scope="standalone", period=END, metric="current_ratio", **kw):
    store, root = historical
    return select_contract_evidence(store, root, company=company, scope=scope, period=period,
                                    metric_id=metric, **kw)


@pytest.mark.parametrize("year", [2023, 2024])
@pytest.mark.parametrize(("company", "scope", "status"), [
    ("SIAME", "standalone", "available"),
    ("SIAME", "consolidated", "available"),
    ("SFBT", "standalone", "missing_input"),
])
def test_historical_coverage(historical, year, company, scope, status):
    result = select(historical, company=company, scope=scope, period=date(year, 12, 31))
    assert result.status == status
    if status == "available":
        assert isinstance(result.value, Decimal)
        assert all(row.publication_date is None and row.period_start is None for row in result.operands)
        assert all(row.source.page > 0 and row.scale == 1 for row in result.operands)


def test_missing_period_and_market_evidence(historical):
    assert select(historical, metric="quick_ratio").status == "missing_input"
    assert select(historical, metric="revenue_growth_pct").status == "incompatible_period"
    assert select(historical, metric="price_to_earnings").status == "insufficient_market_data"
    assert len(FINANCIAL_INDICATORS) == 24


@pytest.mark.parametrize(("change", "status", "reason"), [
    ({"currency": None}, "incompatible_currency", "incompatible_currency"),
    ({"scale": 10}, "invalid_input", "unknown_scale"),
    ({"scope": "consolidated"}, "incompatible_scope", "incompatible_scope"),
    ({"status": "REVIEW_REQUIRED"}, "unverified_input", "unverified_evidence"),
    ({"method": "tesseract_tsv"}, "unverified_input", "unverified_evidence"),
    ({"value": Decimal("123.456789")}, "conflicting_sources", "conflicting_evidence"),
])
def test_invalid_evidence(historical, monkeypatch, change, status, reason):
    store, _ = historical
    snapshot, = store.read_evidence_versions("SIAME")
    target = next(o for o in snapshot.observations
                  if (o.scope, o.period, o.metric) == ("standalone", END, "current_assets")
                  and o.status == "VERIFIED")
    if "method" in change:
        change = {"source": target.source.model_copy(update=change)}
    changed = target.model_copy(update=change)
    observations = [o for o in snapshot.observations if o is not target]
    observations.append(changed)
    if "value" in change:
        observations.append(target)
    monkeypatch.setattr(store, "read_evidence_versions",
                        lambda _: [snapshot.model_copy(update={"observations": observations})])
    result = select(historical)
    assert (result.status, result.unavailable_reason, result.value) == (status, reason, None)


def test_versions_without_authority_are_ambiguous(historical, monkeypatch):
    store, _ = historical
    snapshot, = store.read_evidence_versions("SIAME")
    replacement = snapshot.model_copy(update={"document_hash": "f" * 64})
    monkeypatch.setattr(store, "read_evidence_versions", lambda _: [replacement, snapshot])
    assert select(historical).status == "conflicting_sources"


def test_comparable_periods_and_restatement(historical):
    from app.rag_backend.financial_contract_evidence import PeriodEvidence

    store, _ = historical
    snapshot, = store.read_evidence_versions("SIAME")
    old_end = date(2023, 12, 31)
    key = (snapshot.document_hash, "standalone")
    periods = {
        (*key, END): PeriodEvidence(start=date(2024, 1, 1), fiscal_year=2024, basis="A", reference="fixture"),
        (*key, old_end): PeriodEvidence(start=date(2023, 1, 1), fiscal_year=2023, basis="B", reference="fixture"),
    }
    assert select(historical, metric="revenue_growth_pct", periods=periods).status == "incompatible_period"
    periods[*key, old_end] = periods[*key, old_end].model_copy(update={"basis": "A"})
    result = select(historical, metric="revenue_growth_pct", periods=periods)
    assert result.status == "available"
    assert all(operand.publication_date is None for operand in result.operands)
