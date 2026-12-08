"""Extract aligned financial cells from local PDF tables."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from time import perf_counter
import hashlib
import re
import threading
import unicodedata

import pymupdf as pdf

from .financial_models import Extraction, ExtractRequest, Observation, PageDiagnostic, Source
from .financial_validation import validate

MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 200
# PyMuPDF does not support concurrent use from multiple threads.
PDF_LOCK = threading.Lock()
YEAR = re.compile(r"^(?:(\d{2})[/-](\d{2})[/-])?((?:19|20)\d{2})$")
EXACT = {
    "revenus": "revenue", "chiffre d affaires": "revenue",
    "total des actifs": "assets", "total des actifs courants": "current_assets",
    "total des actifs non courants": "noncurrent_assets",
    "total des passifs": "liabilities", "total des passifs courants": "current_liabilities",
    "total des passifs non courants": "noncurrent_liabilities",
    "total des capitaux propres": "equity",
    "total des capitaux propres apres resultat consolide": "parent_equity",
    "interet des minoritaires": "noncontrolling_equity",
    "stocks": "gross_inventory", "moins provisions sur stocks": "inventory_allowance",
    "credit a moyen et long terme": "long_term_borrowings",
    "concours bancaires et autres passifs financiers": "current_financial_liabilities",
    "total des capitaux propres et passifs": "equity_and_liabilities",
    "total capitaux propres et passifs": "equity_and_liabilities",
    "resultat net de l exercice": "net_income",
    "resultat part du groupe": "parent_income", "resultat hors groupe": "minority_income",
    "resultat de base par action": "reported_eps", "benefice par action": "reported_eps",
    "nombre moyen pondere d actions": "weighted_shares",
    "total des dettes financieres": "financial_debt",
    "total des actifs liquides": "quick_assets",
    "nombre d actions en circulation": "closing_shares",
    "variation de tresorerie": "change_in_cash",
    "tresorerie au debut de l exercice": "opening_cash",
    "tresorerie a la cloture de l exercice": "closing_cash",
    "tresorerie a la fin de l exercice": "closing_cash",
}
PREFIX = {
    "resultat d exploitation": "operating_income",
    "flux de tresorerie provenant de l exploitation": "operating_cash_flow",
    "flux provenant de l exploitation": "operating_cash_flow",
    "flux de tresorerie affectes aux activites d investissement": "investing_cash_flow",
    "flux de tresorerie affectes a l investissement": "investing_cash_flow",
    "flux de tresorerie affectes aux activites de financement": "financing_cash_flow",
    "flux affectes aux activites de financement": "financing_cash_flow",
}


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(
        c for c in text if not unicodedata.combining(c)
    )).split())


def amount(raw: str) -> Decimal | None:
    value = raw.strip().replace("−", "-").replace("’", "'")
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    if negative and value.startswith(("+", "-")):
        return None
    # French locale: comma decimals and grouping by spaces, dots or apostrophes.
    if not re.fullmatch(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?P<sep>[ .'])[0-9]{3}(?:(?P=sep)[0-9]{3})*)(?:,[0-9]{1,6})?", re.sub(r"\s+", " ", value)):
        return None
    number = Decimal(re.sub(r"[\s.']", "", value).replace(",", "."))
    return -number if negative else number


def period(raw: str) -> date | None:
    match = YEAR.fullmatch(raw.strip())
    if match is None:
        return None
    day, month, year = match.groups()
    try:
        return date(int(year), int(month or 12), int(day or 31))
    except ValueError:
        return None


def table_scale(text: str) -> int | None:
    units = set()
    if re.search(r"\b(?:ktnd|kdt|milliers? de dinars)\b", text):
        units.add(1000)
    if re.search(r"\b(?:millions? de dinars)\b", text):
        units.add(1000000)
    if re.search(r"\b(?:en (?:dinars?|tnd|dt)|dinars tunisiens)\b", text):
        units.add(1)
    return next(iter(units)) if len(units) == 1 else None


def statement_type(title: str, context: str) -> str | None:
    for phrase, kind in (("bilan", "balance_sheet"), ("etat de resultat", "income_statement"),
                         ("etat de flux de tresorerie", "cash_flow")):
        if title.startswith(phrase):
            return kind
    if re.search(r"\bnote (?:n )?\d+\b", context):
        return "notes"
    return None


def rows_from_table(page, table, request, digest, scope, *, evidence=None):
    rows = [[cell or "" for cell in row] for row in table.extract()]
    if len(rows) < 3:
        return [], []
    box = pdf.Rect(table.bbox)
    left = 0 if box.x0 < page.rect.width / 2 else page.rect.width / 2
    above = page.get_text(clip=pdf.Rect(left, max(0, box.y0 - 125),
                                       min(page.rect.width, box.x1 + 15), box.y0))
    headers = [clean(row[0]) for row in rows[:6]]
    title = next((header for header in headers if statement_type(header, "")), headers[0])
    context = clean(above)
    statement = statement_type(title, context)
    if statement is None:
        return [], []
    if "consolide" in title.split() or "consolides" in title.split():
        scope = "consolidated"
    for index, row in enumerate(rows[:10]):
        columns = [(column, year) for column, cell in enumerate(row) if column and (year := period(re.sub(r"^Solde au\s+", "", cell.strip(), flags=re.I)))]
        if columns:
            break
    else:
        return [], ["Financial table has no unambiguous year columns"]
    dates = [year for _, year in columns]
    if len(set(dates)) != len(dates):
        return [], ["Financial table has duplicate or out-of-order fiscal periods"]
    scale = table_scale(clean(above + " " + " ".join(cell for row in rows[:index + 1] for cell in row)))
    observations = []
    warnings = set()
    for row_index, row in enumerate(rows[index + 1:], index + 1):
        label = row[0].strip()
        key = clean(label)
        if not key:
            continue
        if statement == "notes" and key == "total" and re.search(r"\bnote (?:n )?\d+ revenus\b", context):
            key = "revenus"
        metric = EXACT.get(key) or next((value for prefix, value in PREFIX.items()
                                         if key == prefix or key.startswith(prefix + " ")), f"line:{key}")
        if statement == "cash_flow" and metric == "net_income":
            metric = "cash_flow_net_income_input"
        elif statement == "cash_flow" and metric == "gross_inventory":
            metric = "cash_flow_inventory_adjustment"
        if statement == "balance_sheet" and label.startswith("-") and key == "provision" and observations:
            # Only attach a provision to stocks when immediately adjacent.
            prior = clean(rows[row_index - 1][0])
            if prior == "stocks":
                metric = "inventory_allowance"
        unit = {"reported_eps": "money_per_share", "weighted_shares": "shares",
                "closing_shares": "shares"}.get(metric, "money")
        multiplier = 1 if unit == "shares" else scale if unit == "money" or scale == 1 else None
        for col, end in columns:
            raw = row[col]
            number = amount(raw)
            if number is None:
                if raw.strip() and raw.strip() not in {"-", "–", "—"}:
                    warnings.add("Unparsed or ambiguous numeric cells")
                continue
            cell_box = table.rows[row_index].cells[col]
            if cell_box is None:
                warnings.add("Numeric cell has no reliable bounding box")
                continue
            observations.append(Observation(
                company=request.company.upper(), company_name=request.company_name, metric=metric,
                label=label, value=number * (multiplier or 1),
                currency="TND" if scale and unit != "shares" else None, scale=multiplier,
                unit=unit, period=end, scope=scope, statement=statement,
                source=Source(filename=request.document_id, page=page.number + 1,
                              bbox=tuple(cell_box), raw_cell=raw, document_hash=digest),
            ))
            if evidence is not None:
                evidence.append((observations[-1], table.rows[row_index].cells[0],
                                 table.rows[index].cells[col], rows[index][col],
                                 above + "\n" + "\n".join(row[0] for row in rows[:index + 1])))
    if not scale:
        warnings.add("Missing or ambiguous scale/currency")
    if scope == "unknown":
        warnings.add("Missing or ambiguous accounting scope")
    return observations, sorted(warnings)


def raster_coverage(page) -> float:
    # Count the union of substantial image strips, without counting overlapping logos twice.
    bounds = page.rect
    rectangles = []
    for image in page.get_image_info():
        rect = pdf.Rect(image["bbox"]) & bounds
        if (rect.width >= bounds.width * .35 and rect.height >= bounds.height * .04
                and image["width"] >= 250 and image["height"] >= 100):
            rectangles.append(rect)
    edges = sorted({x for rect in rectangles for x in (rect.x0, rect.x1)})
    area = 0.0
    for left, right in zip(edges, edges[1:]):
        intervals = sorted((rect.y0, rect.y1) for rect in rectangles if rect.x0 <= left < rect.x1)
        bottom = 0.0
        for start, end in intervals:
            area += (right - left) * max(0, end - max(start, bottom))
            bottom = max(bottom, end)
    return area / abs(bounds)


def is_scan_candidate(coverage: float, text_characters: int) -> bool:
    return (coverage >= .25 and text_characters < 200) or (coverage >= .45 and text_characters < 700)


def extract(data: bytes, request: ExtractRequest, digest: str) -> Extraction:
    start = perf_counter()
    observations = []
    diagnostics = []
    scope = "unknown"
    with PDF_LOCK, pdf.open(stream=BytesIO(data), filetype="pdf") as document:
        if document.needs_pass or not 0 < len(document) <= MAX_PAGES:
            raise ValueError("Encrypted PDF or page limit exceeded")
        for page in document:
            text = page.get_text()
            headings = [clean(line) for line in text.splitlines()]
            if any(line in {"etats financiers consolides", "partie iii etats financiers consolides"} for line in headings):
                scope = "consolidated"
            elif "etats financiers" in headings or "etats financiers individuels" in headings:
                scope = "standalone"
            if "partie iv" in headings:
                scope = "unknown"
            length = len(" ".join(text.split()))
            coverage = raster_coverage(page)
            scan_candidate = is_scan_candidate(coverage, length)
            tables = page.find_tables().tables
            warnings = []
            if length < 200:
                warnings.append("Below RAG text threshold; inspected separately for financial tables")
            if scan_candidate:
                warnings.append("Image-based content requires OCR or manual review")
            for table in tables:
                from .insurance_tables import read_native_table

                insurance = read_native_table(page, table, request, digest, scope)
                if insurance is not None:
                    observations.extend(insurance)
                    continue
                found, table_warnings = rows_from_table(page, table, request, digest, scope)
                observations.extend(found)
                warnings.extend(table_warnings)
            diagnostics.append(PageDiagnostic(page=page.number + 1, text_characters=length,
                                               raster_coverage=round(coverage, 3),
                                               scan_candidate=scan_candidate,
                                               tables=len(tables), warnings=sorted(set(warnings))))
    extracted_at = perf_counter()
    observations, checks = validate(observations)
    return Extraction(document_hash=digest, document_id=request.document_id, company=request.company.upper(),
                      company_name=request.company_name, observations=observations, checks=checks, pages=diagnostics,
                      extraction_ms=round((extracted_at - start) * 1000, 2),
                      validation_ms=round((perf_counter() - extracted_at) * 1000, 2))


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
