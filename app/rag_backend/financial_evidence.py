"""Reconstruct OCR evidence without changing native or historical observations."""
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
import re

from .financial_extraction import EXACT, PREFIX, amount, clean, period, table_scale
from .financial_ocr import DPI
from .financial_validation import POSITIVE_EXPENSE_OPERATING_IDENTITY, review_identity

VERSION = "02.4.2"
TITLES = {"bilan": "balance_sheet", "etat de resultat": "income_statement",
          "etat de flux de tresorerie": "cash_flow"}
ALIASES = {"total des produits d exploitation": "operating_revenue_total",
           "total des charges d exploitation": "operating_expense_total",
           "autres produits d exploitation": "other_operating_revenue",
           "production immobilisee": "capitalized_production",
           "total des capitaux propres avant affectation": "parent_equity",
           "total des interets minoritaires": "noncontrolling_equity",
           "total capitaux propres et passif": "equity_and_liabilities",
           "resultat net de l ensemble consolide": "net_income",
           "flux de tresorerie provenant de affectes a l exploitation": "operating_cash_flow",
           "flux de tresorerie provenant de affectes aux activites d investissement": "investing_cash_flow",
           "flux de tresorerie provenant de affectes aux activites de financement": "financing_cash_flow"}


@dataclass(frozen=True)
class Cell:
    issuer: str
    document_id: str
    digest: str
    page: int
    statement: str
    scope: str
    period: str
    comparative_period: str
    metric: str
    label: str
    hierarchy: str | None
    raw: str
    value: Decimal
    currency: str
    scale: int
    bbox: tuple
    label_bbox: tuple
    header_bbox: tuple
    header_raw: str
    statement_header: str
    scope_source_page: int
    confidence: Decimal | None
    ocr_signature: str
    extraction_version: str = VERSION
    method: str = "tesseract_tsv"
    status: str = "OCR_CANDIDATE"

    @property
    def evidence_id(self):
        return sha256(json.dumps(asdict(self), sort_keys=True, default=str).encode()).hexdigest()


def _text(words):
    return " ".join(word["text"] for word in words)


def _center(word):
    return int(word["left"]) + int(word["width"]) / 2


def _bbox(words):
    return tuple(round(n * 72 / DPI, 2) for n in (
        min(int(w["left"]) for w in words), min(int(w["top"]) for w in words),
        max(int(w["left"]) + int(w["width"]) for w in words),
        max(int(w["top"]) + int(w["height"]) for w in words),
    ))


def reconstruct(lines, *, issuer, document_id, digest, page, ocr_signature, cover_text=""):
    raw_header = " ".join(_text(line) for line in lines[:7])
    header = clean(raw_header).replace("etat de fux de tresorerie", "etat de flux de tresorerie")
    statements = [kind for title, kind in TITLES.items() if re.search(r"\b" + title + r"\b", header)]
    scopes = set(re.findall(r"\b(consolide[s]?|individuel[s]?|standalone)\b", header))
    scope_source = page
    if not scopes:
        scopes = set(re.findall(r"\betats financiers (consolides|individuels)\b", clean(cover_text)))
        scope_source = 1
    if re.search(r"\b(?:usd|eur|gbp|euros?|dollars?)\b", header):
        return []
    consolidated = any(scope.startswith("consolide") for scope in scopes)
    standalone = any(not scope.startswith("consolide") for scope in scopes)
    scale = table_scale(header)
    if len(statements) != 1 or consolidated == standalone or scale is None:
        return []
    scope = "consolidated" if consolidated else "standalone"
    statement = statements[0]
    anchors = []
    for i, line in enumerate(lines[:12]):
        dated = [(w, period(w["text"])) for w in line if re.fullmatch(r"\d{4}|\d{2}[/-]\d{2}[/-]\d{4}", w["text"])]
        dated = [(w, d) for w, d in dated if d and (len(w["text"]) != 4 or "decembre" in header)]
        if len(dated) == 2:
            anchors.append((i, sorted(dated, key=lambda item: _center(item[0]))))
    if len(anchors) != 1:
        return []
    index, ((first, first_date), (second, second_date)) = anchors[0]
    if first_date == second_date:
        return []
    separation = _center(second) - _center(first)
    if separation < 60:
        return []
    cuts = _center(first) - separation / 2, _center(first) + separation / 2, _center(second) + separation
    result = []
    hierarchy = None
    for line in lines[index + 1:]:
        label_words = [w for w in line if _center(w) < cuts[0]]
        label = _text(label_words)
        key = clean(re.sub(r"\s+[a-zA-Z]\d{1,2}$", "", label))
        if not key:
            continue
        amounts = [[w for w in line if a <= _center(w) < b] for a, b in zip(cuts, cuts[1:])]
        if not any(amounts):
            hierarchy = label
            continue
        metric = ALIASES.get(key) or EXACT.get(key) or next(
            (value for prefix, value in PREFIX.items() if key == prefix or key.startswith(prefix + " ")),
            "line:" + key)
        if statement == "cash_flow" and metric == "net_income":
            metric = "cash_flow_net_income_input"
        for (anchor, end), other, words in zip(
                ((first, first_date), (second, second_date)), (second_date, first_date), amounts):
            raw = _text(words)
            value = amount(raw)
            if value is None:
                continue
            conf = [Decimal(w["conf"]) for w in words if w.get("conf") not in (None, "-1")]
            result.append(Cell(issuer, document_id, digest, page, statement, scope, str(end), str(other), metric,
                               label, hierarchy, raw, value * scale, "TND", scale, _bbox(words),
                               _bbox(label_words), _bbox([anchor]), anchor["text"], raw_header, scope_source,
                               min(conf, default=None), ocr_signature))
    return result


CHECKS = (
    ("asset_components", "balance_sheet", "assets", ("current_assets", "noncurrent_assets")),
    ("liability_components", "balance_sheet", "liabilities", ("current_liabilities", "noncurrent_liabilities")),
    ("consolidated_balance", "balance_sheet", "assets", ("liabilities", "parent_equity", "noncontrolling_equity")),
    ("standalone_balance", "balance_sheet", "assets", ("liabilities", "equity")),
    ("reported_balance_total", "balance_sheet", "assets", ("equity_and_liabilities",)),
    ("operating_revenue", "income_statement", "operating_revenue_total",
     ("revenue", "other_operating_revenue", "capitalized_production")),
    ("cash_movement", "cash_flow", "change_in_cash", ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")),
    ("cash_rollforward", "cash_flow", "closing_cash", ("opening_cash", "change_in_cash")),
    *((rule, "income_statement", *review_identity(rule)) for rule in (
        "standalone_operating_income", "consolidated_operating_income", "group_income_allocation"
    )),
    (POSITIVE_EXPENSE_OPERATING_IDENTITY[0], "income_statement",
     *POSITIVE_EXPENSE_OPERATING_IDENTITY[1:]),
)


def reconcile(cells, *, tolerance=Decimal("0")):
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError("Tolerance must be finite and nonnegative")
    groups = {}
    for cell in cells:
        key = cell.issuer, cell.digest, cell.scope, cell.period, cell.statement, cell.currency
        groups.setdefault(key, {}).setdefault(cell.metric, []).append(cell)
    checks = []
    for key, metrics in groups.items():
        for rule, statement, total, parts in CHECKS:
            if rule == POSITIVE_EXPENSE_OPERATING_IDENTITY[0] and not any(
                    cell.method == "pymupdf_native_v1" for cell in metrics.get(total, [])):
                continue
            if (key[4] != statement or rule.startswith("standalone") and key[2] != "standalone"
                    or rule.startswith("consolidated") and key[2] != "consolidated"):
                continue
            fields = (total, *parts)
            inputs = [item for metric in fields for item in metrics.get(metric, [])]
            ambiguous = [metric for metric in fields if len(metrics.get(metric, [])) != 1]
            delta = None
            if not ambiguous:
                values = [metrics[metric][0].value for metric in parts]
                if rule == POSITIVE_EXPENSE_OPERATING_IDENTITY[0]:
                    if values[1] <= 0:
                        continue
                    values[1] = -values[1]
                delta = metrics[total][0].value - sum(values)
            checks.append(dict(rule=rule, version=VERSION, issuer=key[0], digest=key[1], scope=key[2],
                               period=key[3], statement=statement, currency=key[5],
                               result="inconclusive" if delta is None else "passed" if abs(delta) <= tolerance else "failed",
                               delta=delta, tolerance=tolerance, missing_or_ambiguous=ambiguous,
                               evidence=[item.evidence_id for item in inputs]))
    # This canonical identity deliberately crosses the income and cash-flow statements.
    # Keep the statement-specific grouping above for every other control.
    total, parts = review_identity("net_income_cash_flow_input")
    cross_statement = {}
    for cell in cells:
        if (cell.metric, cell.statement) not in {
            ("net_income", "income_statement"), ("cash_flow_net_income_input", "cash_flow")
        }:
            continue
        key = cell.issuer, cell.digest, cell.scope, cell.period, cell.currency
        cross_statement.setdefault(key, {}).setdefault(cell.metric, []).append(cell)
    for key, metrics in cross_statement.items():
        fields = (total, *parts)
        inputs = [item for metric in fields for item in metrics.get(metric, [])]
        ambiguous = [metric for metric in fields if len(metrics.get(metric, [])) != 1]
        delta = None if ambiguous else metrics[total][0].value - sum(
            metrics[metric][0].value for metric in parts)
        checks.append(dict(rule="net_income_cash_flow_input", version=VERSION, issuer=key[0],
                           digest=key[1], scope=key[2], period=key[3], statement="cross_statement",
                           currency=key[4], result="inconclusive" if delta is None else
                           "passed" if abs(delta) <= tolerance else "failed", delta=delta,
                           tolerance=tolerance, missing_or_ambiguous=ambiguous,
                           evidence=[item.evidence_id for item in inputs]))
    return checks


def corroboration(text_pages, cells):
    """Capture explicitly labeled audit evidence and same-metric native note cells separately."""
    results = []
    for cell in cells:
        if (cell.metric != "assets" or cell.statement != "balance_sheet" or cell.scope != "consolidated"):
            continue
        for i, text in enumerate(text_pages, 1):
            normalized = clean(text)
            if ("rapport des commissaires aux comptes" not in normalized or
                    "etats financiers consolides" not in normalized or
                    not re.search(r"\b31 decembre " + cell.period[:4] + r"\b", normalized)):
                continue
            match = re.search(r"(?i)total\s+bilan\s+de[.\s]+([0-9][0-9 \u00a0\u202f,.]*?)\s+TND\b", text)
            if match and (value := amount(match[1])) is not None:
                results.append(dict(type="auditor_narrative", candidate=cell.evidence_id,
                                    page=i, label="total bilan", raw=match[1], value=value,
                                    comparison="agrees" if value == cell.value else "conflicts",
                                    primary=False, digest=cell.digest, version=VERSION))
    return results


def note_checks(observations):
    groups = {}
    for item in observations:
        if item.scope != "unknown":
            key = item.company, item.source.document_hash, item.scope, item.period, item.metric
            groups.setdefault(key, []).append(item)
    results = []
    for key, rows in groups.items():
        primary = [row for row in rows if row.statement != "notes" and row.status == "VERIFIED"]
        notes = [row for row in rows if row.statement == "notes"]
        if not notes or not primary:
            continue
        for note in notes:
            comparable = note.currency and note.scale and all(p.currency == note.currency for p in primary)
            result = ("inconclusive" if not comparable or len({p.value for p in primary}) != 1 else
                      "passed" if primary[0].value == note.value else "failed")
            results.append(dict(rule="comparable_note", version=VERSION, result=result, issuer=key[0],
                                digest=key[1], scope=key[2], period=str(key[3]), metric=key[4], tolerance=Decimal(0),
                                currency_comparable=bool(comparable),
                                primary=[p.source.model_dump() for p in primary], note=note.source.model_dump()))
    return results


def answer_question(question, observations, issuer):
    """Amount-free structured QA baseline. Only reconciled native primary cells can answer."""
    words = clean(question)
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", words))
    scopes = {scope for scope, pattern in (
        ("standalone", r"\b(?:individuel|individuels|standalone)\b"),
        ("consolidated", r"\b(?:consolide|consolides|consolidated)\b"),
    ) if re.search(pattern, words)}
    metrics = {metric for metric, labels in (
        ("revenue", ("chiffre d affaires", "revenue", "revenus")),
        ("net_income", ("resultat net", "net income")),
        ("assets", ("total des actifs", "total assets")),
    ) if any(label in words for label in labels)}
    if len(years) != 1 or len(scopes) != 1 or len(metrics) != 1 or clean(issuer) not in words.split():
        return {"status": "unresolved"}
    year, scope, metric = next(iter(years)), next(iter(scopes)), next(iter(metrics))
    rows = [item for item in observations if item.company == issuer and item.scope == scope
            and str(item.period) == year + "-12-31" and item.metric == metric and item.currency == "TND"
            and item.statement != "notes" and item.status == "VERIFIED"]
    if len({item.value for item in rows}) != 1:
        return {"status": "unavailable"}
    return {"status": "answered", "value": str(rows[0].value),
            "pages": sorted({item.source.page for item in rows})}


