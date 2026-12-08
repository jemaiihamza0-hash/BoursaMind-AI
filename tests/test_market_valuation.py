from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256

import pytest

from app.rag_backend import market_valuation as valuation
from app.rag_backend.financial_contract_evidence import PeriodEvidence
from app.rag_backend.financial_models import CalculationResult, Extraction, FINANCIAL_INDICATORS
from app.rag_backend.financial_store import FinancialStore
from app.rag_backend.lake_models import CorporateAction, MarketSession, Security
from tests.test_financial_contract import END
from tests.test_financial_contract_evidence import historical

DAY = date(2025, 6, 30)
PUBLISHED = date(2025, 4, 20)
RETRIEVED = datetime(2025, 7, 1, tzinfo=timezone.utc)
COMMON = dict(source_id="fixture-feed", source_sha256="f" * 64, retrieved_at=RETRIEVED)


@pytest.fixture
def market(tmp_path, monkeypatch):
    pdf = tmp_path / "fixture.pdf"
    pdf.write_bytes(b"fixture filing, not production data")
    digest = sha256(pdf.read_bytes()).hexdigest()
    fields = {
        "reported_eps": ("2.125", "money_per_share", "income_statement"),
        "net_income": ("2125", "money", "income_statement"),
        "weighted_shares": ("1000", "shares", "income_statement"),
        "closing_shares": ("1000", "shares", "balance_sheet"),
        "equity": ("4250", "money", "balance_sheet"),
    }
    rows = [dict(company="FIXTURE", company_name="Fixture", metric=key, label=key, value=value,
                 currency=None if unit == "shares" else "TND", scale=1, unit=unit, period=END,
                 publication_date=PUBLISHED, scope="standalone", statement=statement, status="VERIFIED",
                 source=dict(filename=pdf.name, page=1, bbox=(0, 0, 1, 1), raw_cell=value, document_hash=digest))
            for key, (value, unit, statement) in fields.items()]
    snapshot = Extraction(document_hash=digest, document_id=pdf.name, company="FIXTURE", company_name="Fixture",
                          observations=rows, checks=[], pages=[dict(page=1, text_characters=50,
                          raster_coverage=0, scan_candidate=False, tables=1, warnings=[])],
                          extraction_ms=0, validation_ms=0)
    store = FinancialStore(tmp_path / "fixture.sqlite")
    store.save(snapshot)
    security = Security(security_id="FIXTURE-BVMT", issuer_id="FIXTURE", symbol="FIX",
                        effective_from=date(2020, 1, 1), currency="TND", ordinary_share_basis="ordinary_only", **COMMON)
    close = MarketSession(security_id=security.security_id, session=DAY, status="traded", close=Decimal("17"), **COMMON)
    action = CorporateAction(security_id=security.security_id, action_id="fixture-dividend", kind="dividend",
                             paid_on=date(2025, 5, 20), ex_date=date(2025, 5, 19), announced_on=PUBLISHED,
                             methodology="cash_per_post_event_share", verified=True, amount=Decimal(".51"),
                             currency="TND", published_at=datetime(2025, 4, 20, tzinfo=timezone.utc), **COMMON)
    state = dict(securities=[security], prices=[close], actions=[action], complete=True, snapshot=snapshot)

    def releases(root, category, *args):
        if category == "securities":
            yield {}, COMMON["source_sha256"], [row.model_dump(mode="json") for row in state["securities"]]
        elif category == "corporate":
            coverage = dict(security_id=security.security_id, sha256=COMMON["source_sha256"],
                            date_basis="payment", complete=state["complete"], start="2023-01-01", end=DAY.isoformat())
            yield {"action_coverage": [coverage]}, COMMON["source_sha256"], [
                row.model_dump(mode="json") for row in state["actions"]]

    monkeypatch.setattr(valuation, "admitted_releases", releases)
    monkeypatch.setattr(valuation, "admitted_rows", lambda *args: (state["prices"], [DAY]))
    monkeypatch.setattr(valuation, "admitted_actions", lambda *args: (state["actions"], {
        "sha256": COMMON["source_sha256"], "start": "2023-01-01", "end": DAY.isoformat(),
    }))
    monkeypatch.setattr(store, "read_evidence_versions", lambda _: [state["snapshot"]])
    periods = {(digest, "standalone", END): PeriodEvidence(start=date(2024, 1, 1),
               fiscal_year=2024, basis="fixture-annual", reference="fixture-pages")}

    def run(metric, **kwargs):
        return valuation.market_valuation(
            store, tmp_path, tmp_path, metric_id=metric, **(dict(company="FIXTURE", scope="standalone",
            valuation_date=DAY, filing_period=END, periods=periods) | kwargs))

    return state, run


@pytest.mark.parametrize(("metric", "method", "expected"), [
    ("price_to_earnings", "reported_eps", "8"),
    ("price_to_earnings", "capitalization", "8"),
    ("price_to_book", "capitalization", "4"),
    ("price_to_book", "book_per_share", "4"),
    ("dividend_yield_pct", "cash_paid", "3"),
])
def test_valuation_methods_and_json(market, metric, method, expected):
    _, run = market
    result = run(metric, method=method)
    assert result.status == "available", result
    assert result.value == Decimal(expected)
    assert CalculationResult.model_validate_json(result.model_dump_json()) == result
    assert result.evidence_status == "verified_calculation"
    assert any(s.method == "market_security" and s.page is None for s in result.sources)
    assert len(FINANCIAL_INDICATORS) == 24


@pytest.mark.parametrize(("key", "changes", "metric", "method", "reason"), [
    ("reported_eps", {"publication_date": None}, "price_to_earnings", None, "unknown_publication_date"),
    ("reported_eps", {"publication_date": DAY}, "price_to_earnings", None, "future_publication_date"),
    ("reported_eps", {"status": "REVIEW_REQUIRED"}, "price_to_earnings", None, "unverified_evidence"),
    ("net_income", {"value": Decimal("-1")}, "price_to_earnings", "capitalization", "invalid_denominator"),
    ("equity", {"value": Decimal("-1")}, "price_to_book", None, "invalid_denominator"),
    ("closing_shares", {"value": Decimal("1000.5")}, "price_to_book", None, "incompatible_share_count"),
    ("closing_shares", {"value": Decimal("1001")}, "price_to_earnings", "capitalization", "incompatible_share_count"),
    ("equity", {"scope": "consolidated"}, "price_to_book", None, "incompatible_scope"),
])
def test_filing_refusals(market, key, changes, metric, method, reason):
    state, run = market
    source = state["snapshot"]
    state["snapshot"] = source.model_copy(update={"observations": [
        row.model_copy(update=changes) if row.metric == key else row for row in source.observations]})
    result = run(metric, method=method)
    assert result.unavailable_reason == reason and result.value is None, result


@pytest.mark.parametrize(("case", "reason"), [
    ("unknown_security", "unknown_security"), ("ambiguous", "ambiguous_security"),
    ("no_close", "missing_market_price"), ("adjusted", "invalid_market_price"),
    ("currency", "incompatible_currency"), ("undated", "missing_market_date"),
    ("split", "unresolved_corporate_action"), ("dividends", "incomplete_dividends"),
    ("empty", "incomplete_dividends"), ("conflict", "conflicting_evidence"),
])
def test_market_refusals(market, monkeypatch, case, reason):
    state, run = market
    if case == "unknown_security":
        state["securities"].clear()
    elif case == "ambiguous":
        state["securities"].append(state["securities"][0].model_copy(update={"security_id": "another"}))
    elif case == "no_close":
        state["prices"].clear()
    elif case in {"adjusted", "currency", "undated"}:
        updates = {"adjusted": {"price_basis": "adjusted"}, "currency": {"currency": "EUR"},
                   "undated": {"retrieved_at": datetime(2025, 6, 29, tzinfo=timezone.utc)}}
        state["prices"][0] = state["prices"][0].model_copy(update=updates[case])
    elif case == "split":
        state["actions"][0] = state["actions"][0].model_copy(update={"kind": "split"})
    elif case == "dividends":
        state["complete"] = False
    elif case == "empty":
        state["actions"].clear()
    else:
        from app.rag_backend import market_reasoning

        first = state["prices"][0]
        second = first.model_copy(update={"close": Decimal("18"), "source_sha256": "e" * 64})

        def competing_releases(*_, **__):
            for row in (first, second):
                yield {"trading_calendar": [DAY.isoformat()]}, row.source_sha256, [row.model_dump(mode="json")]

        monkeypatch.setattr(market_reasoning, "admitted_releases", competing_releases)
        monkeypatch.setattr(valuation, "admitted_rows", market_reasoning.admitted_rows)
    result = run("dividend_yield_pct")
    assert result.unavailable_reason == reason and result.value is None, result


def test_missing_shares_and_exact_decimal(market):
    state, run = market
    snapshot = state["snapshot"]
    state["snapshot"] = snapshot.model_copy(update={"observations": [
        row for row in snapshot.observations if row.metric != "closing_shares"]})
    assert run("price_to_book").status == "missing_input"
    state["prices"][0] = state["prices"][0].model_copy(update={"close": Decimal("17.00000002125")})
    assert run("price_to_earnings").value == Decimal("8.00000001")


def test_api_market_contract_on_unpopulated_local_lake(historical, monkeypatch):
    from fastapi.testclient import TestClient
    from app import config
    from app.rag_backend import control_api
    from app.rag_backend.main import app

    store, root = historical
    monkeypatch.setattr(config, "DOCUMENT_DIR", root)
    monkeypatch.setattr(config, "LAKE_ROOT", root / "empty-lake")
    monkeypatch.setitem(app.dependency_overrides, control_api.read.dependency,
                        lambda: ({"database": str(store.path)}, None))
    with TestClient(app) as client:
        params = {"company": "SIAME", "period": DAY.isoformat(), "scope": "standalone",
                  "metric_id": "price_to_earnings", "filing_period": END.isoformat()}
        response = client.get("/admin/control/financial-calculation", params=params)
        assert response.status_code == 200
        result = CalculationResult.model_validate(response.json())
        assert result.status == "insufficient_market_data" and result.unavailable_reason == "unknown_security"
        invalid = client.get("/admin/control/financial-calculation", params=params | {"method": "bad"})
        assert invalid.status_code == 422
