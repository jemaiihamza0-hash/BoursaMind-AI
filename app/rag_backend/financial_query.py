"""Deterministic parsing for financial retrieval questions.

This module deliberately extracts only high-confidence constraints.  It does not
guess an issuer, period, statement scope, or metric when the question is vague.
"""
from dataclasses import dataclass
import re
import unicodedata


def normalized_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


METRIC_ALIASES = {
    "revenue": ("revenue", "revenues", "revenu", "revenus", "chiffre d affaires", "turnover", "sales"),
    "net_income": ("net income", "net profit", "resultat net", "benefice net", "perte nette"),
    "operating_income": ("operating income", "operating profit", "resultat d exploitation"),
    "assets": ("total assets", "assets", "total actif", "total des actifs", "actifs totaux", "actif total"),
    "liabilities": ("total liabilities", "liabilities", "total des passifs", "passifs", "passif total"),
    "equity": ("equity", "capitaux propres"),
    "parent_equity": ("equity attributable to the parent", "parent equity",
                      "capitaux propres part du groupe", "capitaux propres attribuables a la societe mere"),
    "current_assets": ("current assets", "actifs courants"),
    "current_liabilities": ("current liabilities", "passifs courants"),
    "operating_cash_flow": ("operating cash flow", "cash flow from operations", "flux de tresorerie provenant de l exploitation", "flux provenant de l exploitation"),
    "revenue_growth_pct": ("revenue growth", "sales growth", "croissance du chiffre d affaires", "evolution des revenus"),
    "net_profit_margin_pct": ("net profit margin", "net margin", "marge nette"),
    "roe": ("return on equity", "roe", "rentabilite des capitaux propres"),
    "roa": ("return on assets", "roa", "rentabilite des actifs"),
    "current_ratio": ("current ratio", "ratio de liquidite generale"),
    "debt_to_equity": ("debt to equity", "gearing", "dette sur capitaux propres"),
}


def normalize_metric(value: str) -> str | None:
    clean = normalized_text(value)
    if clean in METRIC_ALIASES:
        return clean
    for canonical, aliases in METRIC_ALIASES.items():
        if any(normalized_text(alias) == clean for alias in aliases):
            return canonical
    return None


@dataclass(frozen=True)
class FinancialQuery:
    companies: tuple[str, ...] = ()
    years: tuple[int, ...] = ()
    scope: str | None = None
    metrics: tuple[str, ...] = ()
    ambiguous_scope: bool = False
    unsupported: bool = False


def parse_financial_query(question: str, companies: tuple[str, ...] = ("SIAME", "SFBT", "OTH")) -> FinancialQuery:
    clean = normalized_text(question)
    found_companies = tuple(company for company in companies if re.search(rf"\b{re.escape(company.casefold())}\b", clean))
    years = tuple(dict.fromkeys(int(year) for year in re.findall(r"\b(?:19|20)\d{2}\b", clean)))
    standalone = bool(re.search(r"\b(individuel(?:s|le|les)?|standalone|company only|social(?:e|es)?)\b", clean))
    consolidated = bool(re.search(r"\b(consolide(?:s|e|es)?|consolidated|group|groupe)\b", clean))
    scope = "standalone" if standalone and not consolidated else "consolidated" if consolidated and not standalone else None
    metrics = []
    parent_equity = "|".join(re.escape(alias) for alias in METRIC_ALIASES["parent_equity"])
    for canonical, aliases in METRIC_ALIASES.items():
        metric_text = re.sub(rf"\b(?:{parent_equity})\b", " ", clean) if canonical == "equity" else clean
        if any(re.search(rf"\b{re.escape(normalized_text(alias))}\b", metric_text) for alias in aliases):
            metrics.append(canonical)
    market_request = bool(re.search(r"\b(closing price|share price|stock price|cours de cloture|prix de l action)\b", clean))
    # Uppercase issuer-like symbols are treated as unknown only in an explicitly
    # financial question. This prevents silently answering for an unregistered issuer.
    symbols = set(re.findall(r"\b[A-Z][A-Z0-9]{2,7}\b", question))
    ignored = {"WHAT", "GIVE", "TOTAL", "ROE", "ROA", "TND", "PDF"}
    unknown_company = bool(symbols - set(companies) - ignored) and bool(metrics or re.search(r"profit|revenue|actif|resultat|consol", clean))
    return FinancialQuery(found_companies, years, scope, tuple(metrics), standalone and consolidated,
                          market_request or unknown_company)


def record_matches(row: dict, query: FinancialQuery) -> bool:
    """Apply only constraints supported by index metadata or page text."""
    haystack = normalized_text(" ".join(str(row.get(key, "")) for key in ("file", "text", "company", "scope", "period")))
    metadata_companies = {str(value).upper() for value in row.get("companies", ())}
    if query.companies and metadata_companies and not metadata_companies.intersection(query.companies):
        return False
    if query.companies and not metadata_companies and not any(normalized_text(company) in haystack for company in query.companies):
        return False
    metadata_years = {int(value) for value in row.get("years", ())}
    if query.years and metadata_years and not metadata_years.intersection(query.years):
        return False
    if query.years and not metadata_years and not any(str(year) in haystack for year in query.years):
        return False
    if query.scope:
        metadata_scopes = set(row.get("scopes", ()))
        if metadata_scopes and query.scope not in metadata_scopes:
            return False
        scope_terms = ("consolide", "consolidated", "groupe") if query.scope == "consolidated" else ("individuel", "standalone", "societe")
        explicit_other = ("individuel", "standalone") if query.scope == "consolidated" else ("consolide", "consolidated")
        if not metadata_scopes and any(term in haystack for term in explicit_other) and not any(term in haystack for term in scope_terms):
            return False
    return True


def metadata_preferred_records(records: list[dict], query: FinancialQuery) -> list[dict]:
    """Use verified page metadata as authoritative when it can answer filters.

    Unstructured pages remain eligible for broad narrative questions, but they
    cannot override a structured issuer/period/scope constraint.
    """
    if not (query.companies or query.years or query.scope):
        return records
    structured = [row for row in records if row.get("companies") or row.get("years") or row.get("scopes")]
    matched = [row for row in structured if record_matches(row, query)]
    return matched if structured else [row for row in records if record_matches(row, query)]
