"""Bounded, deterministic planning over caller-admitted filing snapshots."""
from collections.abc import Callable
from datetime import date
import re
from typing import Literal

from pydantic import BaseModel

from .financial_models import Extraction
from .financial_query import normalized_text, parse_financial_query

Scope = Literal["standalone", "consolidated"]

PROFILES = {
    "liquidity": ("current_ratio", "quick_ratio", "working_capital_change", "cash_ratio"),
    "profitability": ("net_profit_margin_pct", "operating_margin_pct", "roe_pct", "roa_pct", "net_income_change"),
    "leverage": ("debt_to_equity", "debt_to_assets", "financial_debt_change", "interest_coverage"),
    "earnings_cash": ("net_income_change", "operating_cash_flow_change", "cash_flow_conversion"),
}


class AnalysisPlan(BaseModel):
    question: str
    issuers: tuple[str, ...]
    language: Literal["en", "fr"]
    intent: Literal["overview", "trend", "risk", "swot", "comparison"]
    metrics: tuple[str, ...]
    dimensions: tuple[str, ...] = ()
    requested_years: tuple[int, ...] = ()
    requested_scope: Scope | None = None
    available_periods: tuple[date, ...] = ()
    steps: tuple[str, ...] = ()
    tool: Literal["report", "swot", "compare"] | None = None
    scope: Scope | None = None
    period: date | None = None
    status: Literal["answered", "clarify_scope", "clarify_issuer",
                    "clarify_period", "insufficient_evidence", "unsupported"]


def plan_analysis(question: str, issuers: tuple[str, ...],
                  versions: Callable[[str], list[Extraction]]) -> AnalysisPlan:
    query = parse_financial_query(question, issuers)
    clean = normalized_text(question)
    french = bool(re.search(r"\b(analyse|analysez|explique|expliquez|quel(?:le)?s?|les|des|est ce|et|pourquoi|comparez)\b", clean))
    comparison = len(query.companies) == 2 and bool(re.search(r"\b(compare|comparez|comparaison|versus|vs)\b", clean))
    earnings = re.search(r"benefice|resultat net|earnings|net profit|net income", clean)
    cash = re.search(r"cash flow|flux de tresorerie", clean)
    dimensions = tuple(name for name, matched in (
        ("earnings_cash", cash),
        ("liquidity", re.search(r"liquidit|working capital|fonds de roulement", clean)),
        ("profitability", re.search(r"profitabilit|rentabilit|marge|margin", clean)),
        ("leverage", re.search(r"leverage|solvabilit|endettement|debt", clean)),
    ) if matched)
    if not dimensions and not query.metrics and not comparison:
        dimensions = tuple(PROFILES)
    metrics = tuple(dict.fromkeys((*query.metrics, *(metric for name in dimensions for metric in PROFILES[name]))))
    if re.search(r"change|variation|evolu", clean):
        metrics = tuple(dict.fromkeys((*metrics, *(metric + "_change" for metric in query.metrics
                                                   if metric in ("revenue", "net_income", "assets")))))
    intent = ("comparison" if comparison else "swot" if "swot" in clean.split()
              else "risk" if re.search(r"risque|risk|weakness|faiblesse", clean)
              else "trend" if earnings and cash or re.search(r"change|improv|evolu|augmen|declin|deterior", clean) else "overview")
    base = dict(question=question, issuers=query.companies, language="fr" if french else "en",
                intent=intent, metrics=metrics, dimensions=dimensions,
                requested_years=query.years, requested_scope=query.scope)
    beyond_evidence = re.search(
        r"\b(?:should i (?:buy|sell)|do you recommend (?:buying|selling)|"
        r"(?:dois je|je dois) (?:acheter|vendre)|recommandez vous (?:d acheter|de vendre)|"
        r"what caused|qu est ce qui a cause|opcvm|sicav|nav per unit|valeur liquidative)\b",
        clean,
    )
    if query.unsupported or beyond_evidence:
        return AnalysisPlan(**base, status="unsupported")
    if not query.companies:
        return AnalysisPlan(**base, status="clarify_issuer")
    if len(query.companies) > 1 and not comparison:
        return AnalysisPlan(**base, status="unsupported")
    if query.ambiguous_scope:
        return AnalysisPlan(**base, status="clarify_scope")
    raw_dates = re.findall(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b", question)
    if len(query.years) > 1 or len(set(raw_dates)) > 1:
        return AnalysisPlan(**base, status="clarify_period")
    try:
        exact_date = date.fromisoformat(raw_dates[0]) if raw_dates else None
    except ValueError:
        return AnalysisPlan(**base, status="clarify_period")
    eligible = []
    for issuer in query.companies:
        eligible.append({
            (obs.scope, obs.period)
            for snapshot in versions(issuer) for obs in snapshot.observations
            if obs.company.upper() == issuer and obs.status == "VERIFIED"
            and obs.statement != "notes" and obs.scope in ("standalone", "consolidated")
            and (query.scope is None or obs.scope == query.scope)
            and (not query.years or obs.period.year in query.years)
            and (exact_date is None or obs.period == exact_date)
        })
    choices = set.intersection(*eligible)
    if not choices:
        return AnalysisPlan(**base, status="insufficient_evidence")
    scopes = {scope for scope, _ in choices}
    periods = {period for _, period in choices}
    base["available_periods"] = tuple(sorted(periods))
    if len(scopes) != 1:
        return AnalysisPlan(**base, status="clarify_scope")
    if len({(period.month, period.day) for period in periods}) > 1:
        return AnalysisPlan(**base, status="clarify_period")
    tool = "compare" if comparison else "swot" if intent == "swot" else "report"
    return AnalysisPlan(**base, status="answered", scope=scopes.pop(), period=max(periods), tool=tool,
                        steps=("resolve_filing", tool, "select_requested_evidence"))
