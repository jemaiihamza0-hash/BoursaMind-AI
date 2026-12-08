"""Ratios over verified observations from one document, reporting scope and period."""
from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from .financial_models import Metric, Observation, ReportRequest


def contract_metrics_for(store, document_dir, request, *, periods=None, corrections=()):
    """Convert admitted contract results to the existing report metric shape."""
    from .financial_contract_evidence import select_contract_evidence
    from .financial_models import FINANCIAL_INDICATORS

    results = []
    metrics = []
    missing = []
    # Market valuation remains outside the accounting rollout.
    excluded = {"price_to_earnings", "price_to_book", "dividend_yield_pct"}
    if request.sector in {"bank", "insurance"}:
        return metrics, ["Generic accounting ratios are withheld for this sector."], results
    for metric_id in FINANCIAL_INDICATORS:
        if metric_id in excluded:
            continue
        result = select_contract_evidence(
            store, document_dir, company=request.company, period=request.period,
            scope=request.scope, metric_id=metric_id, periods=periods,
            corrections=corrections, document_hash=request.document_hash,
        )
        results.append(result)
        if result.status == "available":
            value = result.value if result.unit == "money" else result.value.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
            metrics.append(Metric(name=metric_id, value=value, sources=list(result.sources)))
        else:
            missing.append(f"{metric_id}: {result.status} ({result.unavailable_reason})")
    return metrics, missing, results


def resolve_observations(observations, request):
    groups = {}
    for obs in observations:
        if (obs.company.upper() == request.company.upper() and obs.scope == request.scope
                and obs.status == "VERIFIED" and obs.statement != "notes"):
            groups.setdefault((obs.period, obs.metric), []).append(obs)
    values, conflicts = {}, {}
    for key, rows in groups.items():
        signatures = {(row.value, row.currency, row.unit, row.statement) for row in rows}
        if len(signatures) != 1:
            conflicts[key] = rows
        else:
            values[key] = min(rows, key=lambda row: (row.source.document_hash, row.source.page, row.source.bbox))
    return values, conflicts


def metrics_for(observations: list[Observation], request: ReportRequest) -> tuple[list[Metric], list[str]]:
    values, conflicts = resolve_observations(observations, request)
    end = request.period
    try:
        prior = end.replace(year=end.year - 1)
    except ValueError:
        prior = date(end.year - 1, 2, 28)
    if end.day == monthrange(end.year, end.month)[1]:
        prior = prior.replace(day=monthrange(prior.year, prior.month)[1])

    def get(name, when=end):
        return values.get((when, name))

    metrics, missing = [], [
        f"{metric} ({period}): unresolved conflict: " +
        "; ".join(f"{row.source.filename} p.{row.source.page} [{row.source.document_hash}]"
                  for row in rows)
        for (period, metric), rows in conflicts.items()
    ]

    def sources(items):
        return list({(item.source.document_hash, item.source.page, item.source.bbox): item.source
                     for item in items}.values())

    def difference(name, left, right, formula, *, nonnegative_right=False):
        if left is None or right is None:
            missing.append(f"{name}: missing verified inputs")
        elif (left.unit != "money" or right.unit != "money" or left.currency is None
              or left.currency != right.currency or (nonnegative_right and right.value < 0)):
            missing.append(f"{name}: incompatible inputs")
        else:
            metrics.append(Metric(name=name, value=left.value - right.value,
                                  sources=sources((left, right)), limitations=[formula]))

    def ratio(name, numerator, denominator, *, percent=False, growth=False, average=False, limitations=()):
        items = (*numerator, *denominator)
        if any(item is None for item in items):
            missing.append(f"{name}: missing verified inputs")
            return
        if len({item.currency for item in items if item.unit != "shares"}) > 1 or any(
                item.currency is None for item in items if item.unit != "shares"):
            missing.append(f"{name}: incompatible or unknown currency")
            return
        top = sum(item.value for item in numerator)
        bottom = sum(item.value for item in denominator)
        if average:
            bottom /= len(denominator)
        if bottom <= 0 or (name in {"debt_to_equity", "debt_to_assets"} and top < 0):
            missing.append(f"{name}: invalid denominator or debt sign")
            return
        factor = Decimal(100 if percent else 1)
        value = ((top / bottom - int(growth)) * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        metrics.append(Metric(name=name, value=value, sources=sources(items), limitations=list(limitations)))

    equity = ("parent_equity", "noncontrolling_equity") if request.scope == "consolidated" else ("equity",)
    income = get("net_income")
    revenue = get("revenue")
    ocf = get("operating_cash_flow")
    if request.sector in {"bank", "insurance"}:
        missing.append("Generic industrial profitability, liquidity and leverage ratios are withheld for this sector.")
    else:
        ratio("revenue_growth_pct", (revenue,), (get("revenue", prior),), percent=True, growth=True)
        ratio("net_profit_margin_pct", (income,), (revenue,), percent=True)
        ratio("operating_margin_pct", (get("operating_income"),), (revenue,), percent=True)
        for label, keys in (("roe", equity), ("roa", ("assets",))):
            current = tuple(get(key) for key in keys)
            opening = tuple(get(key, prior) for key in keys)
            use_average = all(item is not None for item in opening)
            # Sum equity components in each period, then divide by the two periods.
            basis = current + opening if use_average else current
            ratio(label + ("_pct" if use_average else "_closing_balance_pct"),
                  (income, income) if use_average else (income,), basis, percent=True,
                  limitations=() if use_average else ("Uses closing balance only.",))
        debt = (get("financial_debt"),)
        ratio("debt_to_equity", debt, tuple(get(key) for key in equity))
        ratio("debt_to_assets", debt, (get("assets"),))
        ratio("current_ratio", (get("current_assets"),), (get("current_liabilities"),))
        # Use explicitly verified quick assets, excluding inventory and prepayments.
        ratio("quick_ratio", (get("quick_assets"),), (get("current_liabilities"),))
        ratio("operating_cash_flow_to_current_liabilities", (ocf,), (get("current_liabilities"),))
        ratio("operating_cash_flow_margin_pct", (ocf,), (revenue,), percent=True)
        for name, key in (("net_profit_growth_pct", "net_income"), ("asset_growth_pct", "assets")):
            ratio(name, (get(key),), (get(key, prior),), percent=True, growth=True)
        ratio("equity_growth_pct", tuple(get(key) for key in equity),
              tuple(get(key, prior) for key in equity), percent=True, growth=True)
        ratio("gross_margin_pct", (get("gross_profit"),), (revenue,), percent=True)
        ratio("cash_flow_conversion", (ocf,), (income,))
        ratio("cash_flow_to_debt", (ocf,), debt)
        ratio("cash_ratio", (get("cash_and_cash_equivalents"),), (get("current_liabilities"),))
        ratio("interest_coverage", (get("operating_income"),), (get("interest_expense"),))
        difference("working_capital", get("current_assets"), get("current_liabilities"),
                   "Current assets minus current liabilities.")
        for key in ("revenue", "net_income", "assets", "operating_cash_flow", "financial_debt"):
            difference(key + "_change", get(key), get(key, prior),
                       "Current period less comparable prior-year period.")
        working_capital_inputs = [get(key, period) for period in (end, prior)
                                  for key in ("current_assets", "current_liabilities")]
        if all(working_capital_inputs) and all(
                item.currency == "TND" and item.unit == "money" for item in working_capital_inputs):
            assets, liabilities, prior_assets, prior_liabilities = working_capital_inputs
            metrics.append(Metric(
                name="working_capital_change",
                value=(assets.value - liabilities.value) - (prior_assets.value - prior_liabilities.value),
                sources=sources(working_capital_inputs),
                limitations=["Change in current assets less current liabilities versus the comparable prior year."],
            ))
        else:
            missing.append("working_capital_change: missing or incompatible verified inputs")
        difference("net_debt", get("financial_debt"), get("cash_and_cash_equivalents"),
                   "Financial debt minus cash and cash equivalents.", nonnegative_right=True)
        difference("free_cash_flow", ocf, get("capital_expenditure"),
                   "Operating cash flow minus cash paid to acquire tangible and intangible fixed assets.",
                   nonnegative_right=True)
    attributable = get("parent_income") if request.scope == "consolidated" else income
    ratio("eps", (attributable,), (get("weighted_shares"),))
    price, closing_shares = get("market_price"), get("closing_shares")
    eps = get("reported_eps")
    weighted_shares = get("weighted_shares")
    if eps is None and attributable and weighted_shares and weighted_shares.value > 0:
        eps = attributable.model_copy(update={"value": attributable.value / weighted_shares.value})
    book = get("parent_equity" if request.scope == "consolidated" else "equity")
    if price and price.value > 0:
        ratio("price_to_earnings", (price,), (eps,))
        if metrics and weighted_shares and get("reported_eps") is None and metrics[-1].name == "price_to_earnings":
            metrics[-1].sources.append(weighted_shares.source)
        if closing_shares and closing_shares.value > 0 and book and book.value > 0:
            ratio("price_to_book", (price.model_copy(update={"value": price.value * closing_shares.value}),),
                  (book,))
            metrics[-1].sources.append(closing_shares.source)
        else:
            missing.append("price_to_book: missing or invalid verified share and equity inputs")
    else:
        missing.append("P/E and P/B: missing valid verified market price")
    return metrics, missing
