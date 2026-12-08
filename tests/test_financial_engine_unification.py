from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from app.evidence.evidence_guard import calculate as guard
from app.rag_backend.financial_engine import calculate_financials
from app.rag_backend.financial_models import calculate_indicator
from app.rag_backend.schemas import FinancialInput
from tests.test_financial_contract import END, operand
from tests.test_financial_contract_evidence import historical, select


@pytest.mark.parametrize(("metric", "values", "expected"), [
    ("roce_pct", {"operating_income": "12", "assets_open": "90", "assets_close": "110",
                  "current_liabilities_open": "20", "current_liabilities_close": "20"}, "15"),
    ("asset_turnover", {"revenue": "120", "assets_open": "90", "assets_close": "110"}, "1.2"),
    ("roe_pct", {"net_income": "12", "equity_open": "40", "equity_close": "60"}, "24"),
    ("roa_pct", {"net_income": "12", "assets_open": "90", "assets_close": "110"}, "12"),
    ("roe_closing_balance_pct", {"net_income": "12", "equity_close": "60"}, "20"),
    ("roa_closing_balance_pct", {"net_income": "12", "assets_close": "100"}, "12"),
    ("operating_margin_pct", {"operating_income": "12", "revenue": "120"}, "10"),
    ("gross_margin_pct", {"gross_profit": "24", "revenue": "120"}, "20"),
    ("current_ratio", {"current_assets": "30", "current_liabilities": "20"}, "1.5"),
    ("revenue_growth_pct", {"revenue": "120", "revenue_prior": "100"}, "20"),
])
def test_advanced_fixture(metric, values, expected):
    rows = []
    for name, amount in values.items():
        prior = name.endswith(("_open", "_prior"))
        rows.append(operand(name, amount, period_start=date(2023 if prior else 2024, 1, 1),
                            period_end=date(2023, 12, 31) if prior else END,
                            fiscal_year=2023 if prior else 2024))
    result = calculate_indicator(metric, rows, period=END, scope="standalone")
    assert result.status == "available" and result.value == Decimal(expected)


def test_parity_and_invalid_inputs():
    data = FinancialInput(company="fixture", revenue_current=120, revenue_previous=100,
                          net_profit=12, equity=60, debt=30, total_assets=100)
    legacy = calculate_financials(data)
    for operation, a, b, unit, metric in (
        ("growth_percent", 120, 100, "percent", "revenue_growth_pct"),
        ("percent", 12, 120, "percent", "net_profit_margin_pct"),
        ("ratio", 30, 60, "ratio", "debt_to_equity"),
    ):
        assert guard(operation, [(Fraction(a), "TND"), (Fraction(b), "TND")], unit, 2) == legacy.metrics[metric]
    for b in ("0", "-1"):
        result = calculate_indicator("current_ratio", [operand("current_assets", "20"),
                                     operand("current_liabilities", b)], period=END, scope="standalone")
        assert result.status == "invalid_denominator"


def test_structured_parity_and_advanced_metrics(historical):
    from app.rag_backend.financial_contract_evidence import PeriodEvidence
    from app.rag_backend.financial_metrics import contract_metrics_for, metrics_for
    from app.rag_backend.financial_models import ReportRequest

    store, root = historical
    snapshot, = store.read_evidence_versions("SIAME")
    request = ReportRequest(company="SIAME", period=END, scope="standalone")
    metadata = {(snapshot.document_hash, "standalone", date(year, 12, 31)):
                PeriodEvidence(start=date(year, 1, 1), fiscal_year=year,
                               basis="fixture", reference="test metadata, not historical evidence")
                for year in (2023, 2024)}
    metrics, _, details = contract_metrics_for(store, root, request, periods=metadata)
    values = {row.name: row.value for row in metrics}
    old = {row.name: row.value for row in metrics_for(snapshot.observations, request)[0]}
    for key in ("revenue_growth_pct", "net_profit_margin_pct", "current_ratio", "roe_pct", "roa_pct"):
        assert values[key] == old[key]
    assert all(result.status == "available" for result in details
               if result.metric_id in {"roce_pct", "asset_turnover"})


@pytest.mark.parametrize("year", [2023, 2024])
@pytest.mark.parametrize(("company", "scope"), [("SIAME", "standalone"), ("SIAME", "consolidated"),
                                               ("SFBT", "standalone")])
def test_historical_advanced_refusal(historical, year, company, scope):
    for metric in ("roce_pct", "asset_turnover", "free_cash_flow", "debt_to_equity"):
        result = select(historical, company=company, scope=scope, period=date(year, 12, 31), metric=metric)
        assert result.status in {"missing_input", "incompatible_period", "unverified_input"}
        assert result.value is None


def test_public_routes(historical, monkeypatch):
    from fastapi.testclient import TestClient
    from app.rag_backend import financial_api
    from app.rag_backend.main import app

    store, root = historical
    monkeypatch.setattr(financial_api, "store", store)
    monkeypatch.setattr(financial_api, "DOCUMENT_DIR", root)
    monkeypatch.setattr(financial_api.LearningStore, "record_response", lambda *_: None)
    client = TestClient(app)
    payload = dict(company="fixture", revenue_current=120, revenue_previous=100,
                   net_profit=12, equity=60, debt=30, total_assets=100)
    response = client.post("/ai/financial-analysis", json=payload)
    assert response.status_code == 200 and response.json()["metrics"]["roe_pct"] == 20
    swot = client.post("/ai/swot", json=payload)
    assert swot.status_code == 200
    assert {item["evidence_type"] for item in swot.json()["strengths"]} == {"unverified_client_inputs"}
    response = client.post("/ai/financial/report", json={"company": "SIAME",
                           "period": "2024-12-31", "scope": "standalone"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert {"current_ratio", "working_capital"} <= {row["name"] for row in report["metrics"]}
    roce = next(row for row in report["contract_calculations"] if row["metric_id"] == "roce_pct")
    assert roce["status"] == "incompatible_period" and roce["value"] is None
