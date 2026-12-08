"""Answer explicit document fact lookups using validated filing cells."""
from datetime import date
from pathlib import Path
import re

from . import rag
from .data_lake import digest
from .financial_authority import configured_corrections
from .financial_contract_evidence import admitted_facts
from .financial_models import ReportRequest
from .financial_query import normalized_text, parse_financial_query

LABELS = {
    "liabilities": ("total liabilities", "total des passifs"),
    "equity": ("equity", "capitaux propres"),
    "parent_equity": ("equity attributable to the parent", "capitaux propres part du groupe"),
    "assets": ("total assets", "total des actifs"),
    "revenue": ("revenue", "chiffre d’affaires"),
    "net_income": ("net profit", "résultat net"),
    "operating_cash_flow": ("operating cash flow", "flux de trésorerie d’exploitation"),
}


def verified_document_fact(question, store):
    """Return a citation only when one explicit filing cell satisfies the query."""
    words = normalized_text(question)
    if not re.match(r"^(?:what (?:was|were|is)|quel(?:le)?s? (?:etait|etaient|est|sont))\b", words):
        return None
    if re.search(r"\b(?:growth|change|increase|decrease|compare|why|forecast|ratio|"
                 r"croissance|variation|hausse|baisse|pourquoi|prevision|comparaison|"
                 r"quarter|half year|trimestre|semestre|q[1-4]|"
                 r"january|february|march|april|may|june|july|august|september|october|november|december|"
                 r"janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)\b", words):
        return None
    if not store.path.is_file():
        return None
    query = parse_financial_query(question, store.issuers())
    if (query.unsupported or len(query.companies) != 1 or len(query.years) != 1
            or len(query.metrics) != 1 or not query.scope or query.metrics[0] not in LABELS):
        return None
    issuer, = query.companies
    metric, = query.metrics
    year, = query.years
    requested = re.findall(r"\b(?:19|20)\d\d[-/]\d{2}[-/]\d{2}\b|\b\d{2}/\d{2}/(?:19|20)\d\d\b", question)
    if requested and requested != [f"{year}-12-31"]:
        return None
    request = ReportRequest(company=issuer, scope=query.scope, period=date(year, 12, 31))
    matches = [row for row in admitted_facts(store, rag.DOC_DIR, company=issuer,
                                            period=request.period, scope=query.scope,
                                            corrections=configured_corrections())
               if row.metric == metric and row.currency == "TND" and row.unit == "money"]
    if len(matches) != 1:
        return None
    row = matches[0]
    filename = row.source.filename
    if Path(filename).name != filename:
        return None
    try:
        index, _, _ = rag.cached_index(rag.INDEX_FILE)
        if index.get("document_hashes", {}).get(filename) != row.source.document_hash:
            return None
        if digest(rag.DOC_DIR / filename) != row.source.document_hash:
            return None
    except (OSError, ValueError, KeyError):
        return None
    french = words.startswith(("quel ", "quels ", "quelle ", "quelles "))
    scope = ({"standalone": "individuel", "consolidated": "consolidé"}[query.scope]
             if french else query.scope)
    value = format(row.value, ",f").replace(",", " ").replace(".", "," if french else ".")
    label = LABELS[metric][french]
    citation = f"{filename} page {row.source.page}"
    answer = f"{issuer}, {label} ({scope}, {request.period.isoformat()}) : {value} TND [{citation}]."
    return answer, {"file": filename, "page": row.source.page, "score": 1.0}
