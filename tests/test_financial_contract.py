import ast
import json
from datetime import date
from decimal import Decimal, localcontext

import pytest

from app.rag_backend.financial_models import (
    FINANCIAL_CONTRACT_VERSION, FINANCIAL_INDICATORS, CalculationOperand,
    CalculationResult, Source, calculate_indicator,
)

END = date(2024, 12, 31)


def operand(name, amount, **overrides):
    return CalculationOperand(**({
        "name": name, "value": Decimal(amount), "unit": "money", "company": "EXAMPLE",
        "scope": "standalone", "fiscal_year": 2024, "period_end": END,
        "currency": "TND", "scale": 1, "status": "VERIFIED", "data_version": "v1",
        "source": Source(filename="example.pdf", page=2, bbox=(1, 2, 3, 4),
                         raw_cell=amount, document_hash="a" * 64),
    } | overrides))


def calculate(*operands, **options):
    return calculate_indicator("net_profit_margin_pct", operands, period=END,
                               scope="standalone", **options)


def test_registry_definitions_and_dimensions():
    assert FINANCIAL_CONTRACT_VERSION == "1.0.0"
    assert len(FINANCIAL_INDICATORS) == 24
    for key, definition in FINANCIAL_INDICATORS.items():
        assert key == definition.identifier and definition.formula_version == 1
        assert {node.id for node in ast.walk(ast.parse(definition.formula)) if isinstance(node, ast.Name)} == {
            spec.name for spec in definition.operands}
    price_to_book = FINANCIAL_INDICATORS["price_to_book"]
    assert [item.unit for item in price_to_book.operands] == ["market_price", "shares", "money"]
    assert price_to_book.formula == "market_price * shares_outstanding / attributable_equity"
    assert FINANCIAL_INDICATORS["working_capital"].result_unit == "money"


def test_decimal_scale_and_json():
    with localcontext() as context:
        context.prec = 2
        result = calculate(operand("net_income", "1.23456789", scale=1000), operand("revenue", "10000"))
    assert result.value == Decimal("12.3456789")
    serialized = json.loads(result.model_dump_json())["value"]
    assert isinstance(serialized, str) and Decimal(serialized) == result.value
    assert CalculationResult.model_validate_json(result.model_dump_json()) == result
    assert result.evidence_status == "verified_calculation"


@pytest.mark.parametrize(("changes", "status"), [
    ({"value": Decimal(0)}, "invalid_denominator"),
    ({"status": "REVIEW_REQUIRED"}, "unverified_input"),
    ({"source": None}, "unverified_input"),
    ({"scope": "consolidated"}, "incompatible_scope"),
    ({"currency": "EUR"}, "incompatible_currency"),
    ({"period_end": date(2023, 12, 31)}, "incompatible_period"),
    ({"unit": "shares"}, "invalid_input"),
])
def test_refusals(changes, status):
    result = calculate(operand("net_income", "5"), operand("revenue", "10", **changes))
    assert result.status == status and result.value is None and result.unavailable_reason


def test_missing_and_conflicting_sources():
    income = operand("net_income", "5")
    assert calculate(income).status == "missing_input"
    assert calculate(income, operand("revenue", "10"), operand("revenue", "20")).status == "conflicting_sources"


def test_declarative_and_legacy_compatibility():
    from app.rag_backend.financial_engine import calculate_financials
    from app.rag_backend.schemas import FinancialInput

    result = calculate(operand("net_income", "5", status="REVIEW_REQUIRED", source=None),
                       operand("revenue", "10", status="REVIEW_REQUIRED", source=None), declarative=True)
    legacy = calculate_financials(FinancialInput(company="EXAMPLE", revenue_current=10,
        revenue_previous=8, net_profit=5, equity=10, debt=0, total_assets=10))
    assert result.status == "available" and result.evidence_status == "unverified_client_inputs"
    assert result.value == Decimal(str(legacy.metrics["net_profit_margin_pct"]))
