"""Deterministic metrics on figures supplied by the client (/api/v1/financial/analyze).

The inputs are not verified against any document: results are labelled
`unverified_client_inputs`. Arithmetic is Decimal (128 digits, half-even), rounded half-up
to two decimals; the formulas match the published v1 contract."""
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Context, Decimal, localcontext

from app.api.schemas import FinancialInput, FinancialResult

FORMULAS = {
    "revenue_growth_pct": lambda v: 100 * (v["revenue"] / v["revenue_prior"] - 1),
    "net_profit_margin_pct": lambda v: 100 * v["net_income"] / v["revenue"],
    "roe_pct": lambda v: 100 * v["net_income"] / v["equity"],
    "debt_to_equity": lambda v: v["financial_debt"] / v["equity"],
}


def D(value: float) -> Decimal:
    # From the decimal string, not binary float arithmetic.
    return Decimal(str(value))


def r(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def calculate_financials(data: FinancialInput) -> FinancialResult:
    values = {"revenue": D(data.revenue_current), "revenue_prior": D(data.revenue_previous),
              "net_income": D(data.net_profit), "equity": D(data.equity), "financial_debt": D(data.debt)}
    assets = D(data.total_assets)
    warnings: list[str] = []
    if data.total_liabilities is not None:
        difference = assets - (D(data.total_liabilities) + values["equity"])
        if abs(difference) > Decimal("0.01"):
            warnings.append("Balance-sheet identity does not reconcile: assets != total liabilities + equity.")
        if values["financial_debt"] > D(data.total_liabilities):
            warnings.append("Debt exceeds reported total liabilities; verify field definitions.")
    else:
        warnings.append("Total liabilities not provided: cannot verify balance-sheet identity. Debt is not total liabilities.")
    warnings.append("ROE uses supplied equity, not average equity; compare with average-equity ROE when available.")
    with localcontext(Context(prec=128, rounding=ROUND_HALF_EVEN)):
        metrics = {name: r(formula(values)) for name, formula in FORMULAS.items()}
    return FinancialResult(company=data.company, period=data.period, currency=data.currency, metrics=metrics,
                           validation_warnings=warnings, source_references=data.source_references)
