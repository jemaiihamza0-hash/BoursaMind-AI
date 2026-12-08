"""Reproducible financial metrics. Prototype only, not audited accounting advice."""
from decimal import Decimal, ROUND_HALF_UP
from .schemas import FinancialInput, FinancialResult
from .financial_models import indicator_value


def D(value: float) -> Decimal:
    # From string rather than binary float arithmetic.
    return Decimal(str(value))


def r(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def calculate_financials(data: FinancialInput) -> FinancialResult:
    revenue = D(data.revenue_current)
    previous = D(data.revenue_previous)
    profit = D(data.net_profit)
    equity = D(data.equity)
    debt = D(data.debt)
    assets = D(data.total_assets)
    warnings: list[str] = []
    if data.total_liabilities is not None:
        difference = assets - (D(data.total_liabilities) + equity)
        if abs(difference) > Decimal("0.01"):
            warnings.append("Balance-sheet identity does not reconcile: assets != total liabilities + equity.")
        if debt > D(data.total_liabilities):
            warnings.append("Debt exceeds reported total liabilities; verify field definitions.")
    else:
        warnings.append("Total liabilities not provided: cannot verify balance-sheet identity. Debt is not total liabilities.")
    warnings.append("ROE uses supplied equity, not average equity; compare with average-equity ROE when available.")
    return FinancialResult(
        company=data.company, period=data.period, currency=data.currency,
        metrics={
            "revenue_growth_pct": r(indicator_value("revenue_growth_pct", {"revenue": revenue, "revenue_prior": previous})),
            "net_profit_margin_pct": r(indicator_value("net_profit_margin_pct", {"net_income": profit, "revenue": revenue})),
            "roe_pct": r(indicator_value("roe_closing_balance_pct", {"net_income": profit, "equity_close": equity})),
            "debt_to_equity": r(indicator_value("debt_to_equity", {"financial_debt": debt, "equity": equity})),
        },
        validation_warnings=warnings,
        source_references=data.source_references,
    )
