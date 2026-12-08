"""Contracts for the structured financial API."""
import ast
import operator
from datetime import date
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from types import MappingProxyType
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

Scope = Literal["standalone", "consolidated", "unknown"]
Status = Literal["VERIFIED", "REVIEW_REQUIRED", "REJECTED"]
FinancialUnit = Literal["money", "shares", "money_per_share"]
IndicatorUnit = Literal["money", "percent", "multiple"]
UnavailableReason = Literal[
    "missing_operand", "unverified_evidence", "conflicting_evidence",
    "incompatible_scope", "incompatible_period", "incompatible_currency",
    "incompatible_unit", "unknown_scale", "invalid_denominator",
    "invalid_operand", "unsupported_sector", "missing_market_date",
    "incompatible_security", "incomplete_market_coverage",
    "unknown_security", "ambiguous_security", "missing_market_price", "invalid_market_price",
    "unknown_publication_date", "future_publication_date", "incompatible_share_count",
    "unresolved_corporate_action", "incomplete_dividends",
]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ExtractRequest(Request):
    document_id: str = Field(pattern=r"^[\w][\w .-]{0,155}\.pdf$")
    company: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
    company_name: str = Field(min_length=1, max_length=160)


class Source(BaseModel):
    filename: str
    page: int | None
    bbox: tuple[float, float, float, float]
    method: str = "pymupdf_table"
    raw_cell: str
    document_hash: str
    market_reference: dict[str, str] | None = Field(default=None, exclude_if=lambda value: value is None)


class Observation(BaseModel):
    company: str
    company_name: str
    metric: str
    label: str
    value: Decimal
    currency: Literal["TND"] | None
    scale: int | None
    unit: FinancialUnit = "money"
    period: date
    publication_date: date | None = None
    scope: Scope
    statement: Literal["balance_sheet", "income_statement", "cash_flow", "notes"]
    source: Source
    status: Status = "REVIEW_REQUIRED"
    insurance_basis: Literal["gross", "ceded", "net"] | None = Field(default=None, exclude_if=lambda value: value is None)
    insurance_section: Literal["life", "non_life", "balance"] | None = Field(default=None, exclude_if=lambda value: value is None)


class IndicatorOperand(BaseModel, frozen=True):
    name: str
    unit: Literal["money", "shares", "money_per_share", "ratio", "market_price"]


class IndicatorDefinition(BaseModel, frozen=True):
    identifier: str
    name: str
    formula_version: int = 1
    formula: str
    operands: tuple[IndicatorOperand, ...]
    result_unit: IndicatorUnit
    convention: str
    required_evidence: Literal["VERIFIED"] = "VERIFIED"
    currency_policy: Literal["same_known_currency"] = "same_known_currency"
    scale_policy: Literal["normalize_once_to_base_units"] = "normalize_once_to_base_units"


FINANCIAL_CONTRACT_VERSION = "1.0.0"

# Contract for future consumers. Legacy calculators do not consume this registry.
# Monetary operands are already normalized when sourced from Observation.value.
# Opening balances are comparable opening balances; prior flows span the same duration.
# Missing/conflicting evidence yields no numeric result. All division denominators
# must be strictly positive. Round only the final display value.
_MARKET = ("Meme instrument et devise, cours positif a la date d'evaluation, "
           "base par action coherente apres operations sur titres. ")


def _indicator(identifier, name, formula, result_unit, convention, *operands):
    return IndicatorDefinition(
        identifier=identifier, name=name, formula=formula, result_unit=result_unit,
        convention=convention,
        operands=tuple(IndicatorOperand(name=item, unit="money") if isinstance(item, str)
                       else IndicatorOperand(name=item[0], unit=item[1]) for item in operands),
    )


FINANCIAL_INDICATORS = MappingProxyType({item.identifier: item for item in (
    _indicator("gross_margin_pct", "Marge brute", "100 * gross_profit / revenue", "percent",
               "Marge brute et chiffre d'affaires du meme exercice.", "gross_profit", "revenue"),
    _indicator("operating_margin_pct", "Marge opérationnelle", "100 * operating_income / revenue", "percent",
               "Resultat operationnel publie, meme exercice que le chiffre d'affaires.", "operating_income", "revenue"),
    _indicator("net_profit_margin_pct", "Marge nette", "100 * net_income / revenue", "percent",
               "Resultat net total, meme exercice que le chiffre d'affaires.", "net_income", "revenue"),
    _indicator("roe_pct", "ROE", "100 * net_income / ((equity_open + equity_close) / 2)", "percent",
               "Resultat et capitaux propres totaux, minoritaires inclus en consolide. Deux soldes requis.",
               "net_income", "equity_open", "equity_close"),
    _indicator("roa_pct", "ROA", "100 * net_income / ((assets_open + assets_close) / 2)", "percent",
               "Resultat net total et moyenne des actifs d'ouverture et de cloture.",
               "net_income", "assets_open", "assets_close"),
    _indicator("roe_closing_balance_pct", "ROE sur solde de clôture", "100 * net_income / equity_close",
               "percent", "Resultat net total et capitaux propres totaux de cloture.", "net_income", "equity_close"),
    _indicator("roa_closing_balance_pct", "ROA sur solde de clôture", "100 * net_income / assets_close",
               "percent", "Resultat net total et actifs de cloture.", "net_income", "assets_close"),
    _indicator("roce_pct", "ROCE",
               "100 * operating_income / ((assets_open - current_liabilities_open + assets_close - current_liabilities_close) / 2)",
               "percent", "Capitaux employes = actifs totaux moins passifs courants aux deux dates.",
               "operating_income", "assets_open", "current_liabilities_open", "assets_close", "current_liabilities_close"),
    _indicator("current_ratio", "Current ratio", "current_assets / current_liabilities", "multiple",
               "Actifs et passifs courants a la meme cloture.", "current_assets", "current_liabilities"),
    _indicator("quick_ratio", "Quick ratio", "quick_assets / current_liabilities", "multiple",
               "Actifs rapidement realisables verifies, hors stocks et charges payees d'avance.", "quick_assets", "current_liabilities"),
    _indicator("cash_ratio", "Cash ratio", "cash_and_cash_equivalents / current_liabilities", "multiple",
               "Tresorerie et equivalents verifies a la cloture.", "cash_and_cash_equivalents", "current_liabilities"),
    _indicator("working_capital", "Fonds de roulement courant", "current_assets - current_liabilities", "money",
               "Difference a la meme cloture. Le resultat peut etre negatif.", "current_assets", "current_liabilities"),
    _indicator("debt_to_equity", "Dette financière / capitaux propres", "financial_debt / equity", "multiple",
               "Dette financiere brute non negative et capitaux propres totaux a la cloture.", "financial_debt", "equity"),
    _indicator("debt_to_assets", "Dette financière / actifs", "financial_debt / assets", "multiple",
               "Dette financiere brute non negative et actifs totaux a la cloture.", "financial_debt", "assets"),
    _indicator("net_debt_to_ebitda", "Dette nette / EBITDA",
               "(financial_debt - cash_and_cash_equivalents) / ebitda", "multiple",
               "Dette brute et tresorerie non negatives a la cloture. EBITDA annuel verifie, meme perimetre.",
               "financial_debt", "cash_and_cash_equivalents", "ebitda"),
    _indicator("revenue_growth_pct", "Croissance du chiffre d’affaires", "100 * (revenue / revenue_prior - 1)", "percent",
               "Exercices comparables, base strictement positive.", "revenue", "revenue_prior"),
    _indicator("net_profit_growth_pct", "Croissance du résultat net", "100 * (net_income / net_income_prior - 1)", "percent",
               "Resultat total, exercices comparables, base strictement positive.", "net_income", "net_income_prior"),
    _indicator("asset_turnover", "Rotation des actifs", "revenue / ((assets_open + assets_close) / 2)", "multiple",
               "Chiffre d'affaires de l'exercice et actifs moyens sur cet exercice.", "revenue", "assets_open", "assets_close"),
    _indicator("operating_cash_flow", "CFO", "operating_cash_flow", "money",
               "Flux operationnel publie pour l'exercice, signe conserve.", "operating_cash_flow"),
    _indicator("operating_cash_flow_margin_pct", "Marge CFO", "100 * operating_cash_flow / revenue", "percent",
               "Flux operationnel et chiffre d'affaires du meme exercice.", "operating_cash_flow", "revenue"),
    _indicator("free_cash_flow", "Free cash flow", "operating_cash_flow - capital_expenditure", "money",
               "CapEx paye pour les acquisitions corporelles et incorporelles, montant non negatif.",
               "operating_cash_flow", "capital_expenditure"),
    _indicator("price_to_earnings", "PER", "market_price / reported_eps", "multiple",
               _MARKET + "BPA de base annuel attribuable disponible a la date du cours.",
               ("market_price", "market_price"), ("reported_eps", "money_per_share")),
    _indicator("price_to_book", "P/B", "market_price * shares_outstanding / attributable_equity", "multiple",
               _MARKET + "Actions a la date du cours et capitaux propres attribuables publies a cette date.",
               ("market_price", "market_price"), ("shares_outstanding", "shares"), "attributable_equity"),
    _indicator("dividend_yield_pct", "Rendement du dividende", "100 * dividend_per_share / market_price", "percent",
               _MARKET + "Dividendes par action verses sur les douze mois precedents, couverture complete.",
               ("dividend_per_share", "money_per_share"), ("market_price", "market_price")),
)})

CalculationStatus = Literal[
    "available", "missing_input", "unverified_input", "conflicting_sources",
    "incompatible_scope", "incompatible_period", "incompatible_currency",
    "invalid_denominator", "insufficient_market_data", "invalid_input",
]
AccountingScope = Literal["standalone", "consolidated"]
ExactAmount = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=48)]


class CalculationOperand(IndicatorOperand):
    """Amount before scaling. For normalized Observation.value, supply scale=1."""
    company: str
    scope: AccountingScope
    fiscal_year: int
    period_start: date | None = None
    period_end: date
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    scale: int = Field(gt=0)
    value: ExactAmount
    status: Status
    source: Source | None = None
    publication_date: date | None = None
    data_version: str = Field(min_length=1)
    security_id: str | None = None
    market_date: date | None = None
    coverage_complete: bool = False


class CalculationResult(BaseModel, frozen=True):
    metric_id: str
    formula_version: int
    status: CalculationStatus
    value: Decimal | None = None
    unit: IndicatorUnit
    period: date
    scope: AccountingScope
    operands: tuple[CalculationOperand, ...]
    sources: tuple[Source, ...]
    unavailable_reason: UnavailableReason | None = None
    evidence_status: Literal["verified_calculation", "unverified_client_inputs"] | None = None
    currency: str | None = None


def _formula_value(node, values):
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    left = _formula_value(node.left, values)
    right = _formula_value(node.right, values)
    if isinstance(node.op, ast.Div) and right <= 0:
        raise ZeroDivisionError("Formula requires a positive denominator")
    return {ast.Add: operator.add, ast.Sub: operator.sub,
            ast.Mult: operator.mul, ast.Div: operator.truediv}[type(node.op)](left, right)


def indicator_value(metric_id, values):
    """Evaluate normalized numbers. Callers are responsible for evidence admission."""
    with localcontext(Context(prec=128, rounding=ROUND_HALF_EVEN)):
        return _formula_value(ast.parse(FINANCIAL_INDICATORS[metric_id].formula, mode="eval").body, values)


def calculate_indicator(metric_id, operands, *, period, scope, declarative=False):
    """Evaluate a registry formula without consulting stores or legacy engines."""
    definition = FINANCIAL_INDICATORS[metric_id]
    operands = tuple(operands)

    def result(status, reason=None, value=None, currency=None):
        sources = tuple(row.source for row in operands if row.source is not None)
        return CalculationResult(
            metric_id=metric_id, formula_version=definition.formula_version, status=status,
            value=value, unit=definition.result_unit, period=period, scope=scope,
            operands=operands, sources=sources, unavailable_reason=reason, currency=currency,
            evidence_status=("unverified_client_inputs" if declarative else "verified_calculation")
            if status == "available" else None,
        )

    grouped = {}
    for row in operands:
        grouped.setdefault(row.name, []).append(row)
    specs = {spec.name: spec.unit for spec in definition.operands}
    if specs.keys() - grouped.keys():
        return result("missing_input", "missing_operand")
    if grouped.keys() - specs.keys() or any(row.unit != specs[row.name] for row in operands):
        return result("invalid_input", "incompatible_unit")
    if any(row.scope != scope for row in operands) or len({row.company.upper() for row in operands}) != 1:
        return result("incompatible_scope", "incompatible_scope")
    currencies = {row.currency for row in operands if row.unit != "shares"}
    if len(currencies) != 1 or None in currencies:
        return result("incompatible_currency", "incompatible_currency")
    if not declarative and any(row.status != "VERIFIED" or row.source is None or
                               ((row.source.page is None or row.source.page < 1)
                                and not (row.source.market_reference and row.name in {"market_price", "dividend_per_share"}
                                         and definition.identifier in {"price_to_earnings", "price_to_book",
                                                                       "dividend_yield_pct"}))
                               or not row.source.filename or
                               len(row.source.document_hash) != 64 or
                               any(c not in "0123456789abcdef" for c in row.source.document_hash)
                               for row in operands):
        return result("unverified_input", "unverified_evidence")

    with localcontext(Context(prec=128, rounding=ROUND_HALF_EVEN)):
        for rows in grouped.values():
            if len({(row.value * row.scale, row.period_start, row.period_end, row.fiscal_year,
                     row.market_date, row.security_id, row.publication_date, row.coverage_complete)
                    for row in rows}) != 1:
                return result("conflicting_sources", "conflicting_evidence")
        selected = {name: rows[0] for name, rows in grouped.items()}
        price = selected.get("market_price")
        if price:
            if price.market_date != period or not price.security_id or price.value <= 0:
                return result("insufficient_market_data", "missing_market_date")
            for row in selected.values():
                if row is price:
                    continue
                if row.security_id != price.security_id:
                    return result("insufficient_market_data", "incompatible_security")
                if (row.period_end > period or row.publication_date is None or row.publication_date > period
                        or (row.name == "shares_outstanding" and row.market_date != period)
                        or (row.name == "dividend_per_share" and
                            (row.market_date != period or not row.coverage_complete))):
                    return result("insufficient_market_data", "incomplete_market_coverage")
        else:
            current = [row for row in selected.values() if not row.name.endswith(("_open", "_prior"))]
            starts = {row.period_start for row in current if row.period_start is not None}
            years = {row.fiscal_year for row in current}
            if (any(row.period_end != period for row in current) or len(starts) > 1 or len(years) != 1
                    or any(row.period_start and row.period_start > row.period_end for row in operands)):
                return result("incompatible_period", "incompatible_period")
            for row in selected.values():
                if row.name.endswith("_open"):
                    if (len(starts) != 1 or (next(iter(starts)) - row.period_end).days != 1
                            or row.fiscal_year != next(iter(years)) - 1):
                        return result("incompatible_period", "incompatible_period")
                elif row.name.endswith("_prior"):
                    if (len(starts) != 1 or row.period_start is None
                            or (next(iter(starts)) - row.period_end).days != 1
                            or row.fiscal_year != next(iter(years)) - 1
                            or abs((period - next(iter(starts))).days -
                                   (row.period_end - row.period_start).days) > 1):
                        return result("incompatible_period", "incompatible_period")
        values = {name: row.value * row.scale for name, row in selected.items()}
        if any(values.get(name, 0) < 0 for name in
               ("financial_debt", "cash_and_cash_equivalents", "capital_expenditure",
                "dividend_per_share")) or ("shares_outstanding" in values and values["shares_outstanding"] <= 0):
            return result("invalid_input", "invalid_operand")
        try:
            value = indicator_value(metric_id, values)
        except ZeroDivisionError:
            return result("invalid_denominator", "invalid_denominator")
    return result("available", value=value, currency=next(iter(currencies)) if definition.result_unit == "money" else None)


class Check(BaseModel):
    rule: str
    period: date
    scope: Scope
    outcome: Literal["pass", "fail", "inconclusive", "not_applicable"]
    detail: str
    evidence: list[Source] = Field(default_factory=list, exclude_if=lambda value: not value)


class PageDiagnostic(BaseModel):
    page: int
    text_characters: int
    raster_coverage: float
    scan_candidate: bool
    tables: int
    warnings: list[str]


class Extraction(BaseModel):
    document_hash: str
    document_id: str
    company: str
    company_name: str
    observations: list[Observation]
    checks: list[Check]
    pages: list[PageDiagnostic]
    extraction_ms: float
    validation_ms: float


class ExtractionResponse(BaseModel):
    duplicate: bool
    extraction: Extraction


class Selection(Request):
    company: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
    document_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class ReportRequest(Selection):
    scope: Literal["standalone", "consolidated"]
    period: date = Field(ge=date(1900, 1, 1))
    sector: Literal["industrial", "bank", "insurance", "unknown"] = "unknown"
    question: str = Field(default="Summarize the financial results", min_length=1, max_length=1000)
    ai: bool = False
    revenue_change_pct: Decimal | None = Field(default=None, ge=-100, le=100, max_digits=6, decimal_places=2)


class ValidationResponse(BaseModel):
    checks: list[Check]
    counts: dict[Status, int]
    validation_ms: float


class Metric(BaseModel):
    name: str
    value: Decimal
    sources: list[Source]
    limitations: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    text: str
    classification: Literal["verified_source_fact", "verified_calculation", "supported_interpretation", "hypothesis", "missing_information"]
    sources: list[Source] = Field(default_factory=list)
    calculation: Metric | None = None
    limitations: list[str] = Field(default_factory=list)


class ReportSection(BaseModel):
    status: Literal["available", "unavailable"]
    claims: list[Claim]


class Report(BaseModel):
    company: str
    document_hash: str
    scope: Scope
    period: date
    intent: Literal["results", "balance_sheet", "cash_flow", "valuation", "swot"]
    metrics: list[Metric]
    contract_calculations: list[CalculationResult] = Field(default_factory=list)
    claims: list[Claim]
    limitations: list[str]
    ai_status: Literal["disabled", "validated", "fallback"]
    report_ms: float
    company_name: str = ""
    sections: dict[str, ReportSection] = Field(default_factory=dict)
    data_quality: dict[Status, int] = Field(default_factory=dict)
    model_version: str | None = None
    response_id: str = Field(default_factory=lambda: uuid4().hex)


class StructuredSWOT(Report):
    strengths: list[Claim]
    weaknesses: list[Claim]
    opportunities: list[Claim]
    threats: list[Claim]


class FinancialLookup(Selection):
    scope: Literal["standalone", "consolidated"]
    period: date = Field(ge=date(1900, 1, 1))
    metric: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    value: Decimal | None = Field(default=None, max_digits=24, decimal_places=6)
    limit: int = Field(default=20, ge=1, le=50)
