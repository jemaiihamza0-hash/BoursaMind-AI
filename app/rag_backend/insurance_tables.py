"""Read insurance tables from a bounded cell grid with explicit column identities."""
from datetime import date
from math import isfinite
import re

from .financial_models import Observation, Source
from .financial_query import normalized_text

BASES = {
    "gross": r"\b(?:brut(?:e|es|s)?|gross)\b",
    "ceded": r"\b(?:cessions?|cedees?|retrocessions?|ceded)\b",
    "net": r"\b(?:net(?:te|tes|s)?|net of reinsurance)\b",
}
METRICS = {
    "primes emises": "written_premiums",
    "primes emises et acceptees": "written_premiums",
    "primes acquises": "earned_premiums",
    "variation des primes non acquises": "unearned_premium_movement",
    "resultat technique": "technical_result",
    "resultat technique de l assurance vie": "technical_result",
    "resultat technique de l assurance non vie": "technical_result",
    "provisions techniques": "technical_provisions",
    "provisions techniques brutes": "technical_provisions",
    "provisions techniques nettes": "technical_provisions",
    "provision pour primes non acquises": "unearned_premium_provision",
    "provision d assurance vie": "life_provision",
    "provision pour sinistres vie": "life_claims_provision",
    "provision pour sinistres non vie": "nonlife_claims_provision",
    "autres provisions techniques": "other_technical_provisions",
    "autres passifs hors provisions techniques": "other_insurance_liabilities",
    "total des passifs": "insurance_liabilities",
}
DATE = re.compile(r"\b(\d{2})[/.-](\d{2})[/.-](\d{4})\b")


def read_grid(grid, boxes, *, header_rows, label_column, context, scope, issuer, issuer_name,
              filename, digest, page, method):
    """Each grid cell and rectangle must come from the same native/OCR table."""
    from .financial_extraction import amount, table_scale

    context = normalized_text(context)
    scale = table_scale(context)
    if not scale or scope not in {"standalone", "consolidated"} or not 0 < header_rows < len(grid):
        return []
    section = ("non_life" if "assurance non vie" in context else "life" if
               "assurance vie" in context else "balance" if "bilan" in context else None)
    if section is None:
        return []
    width = len(grid[0])
    if not 0 <= label_column < width or len(boxes) != len(grid) or any(
            len(row) != width or len(cells) != width for row, cells in zip(grid, boxes)):
        return []
    columns = {}
    for index in range(label_column + 1, width):
        heading = " ".join(row[index] or "" for row in grid[:header_rows])
        text = normalized_text(heading)
        bases = [basis for basis, pattern in BASES.items() if re.search(pattern, text)]
        dates = set(DATE.findall(heading))
        if len(bases) != 1 or len(dates) != 1:
            continue
        day, month, year = map(int, dates.pop())
        try:
            columns[index] = (bases[0], date(year, month, day))
        except ValueError:
            continue
    result = []
    for row, rectangles in zip(grid[header_rows:], boxes[header_rows:]):
        label = normalized_text(row[label_column] or "")
        metric = METRICS.get(label)
        if not metric:
            continue
        for index, (basis, closing) in columns.items():
            rect = rectangles[index]
            if (list(columns.values()).count((basis, closing)) != 1 or not rect or len(rect) != 4
                    or not all(isfinite(value) for value in rect) or not (rect[0] < rect[2] and rect[1] < rect[3])):
                continue
            raw = row[index] or ""
            value = amount(raw.replace("−", "-").replace("–", "-"))
            if value is None or (label.endswith(" brutes") and basis != "gross"
                                 or label.endswith(" nettes") and basis != "net"):
                continue
            result.append(Observation(company=issuer, company_name=issuer_name, metric=metric, label=row[label_column],
                value=value * scale, currency="TND", scale=scale, period=closing, scope=scope,
                statement="balance_sheet" if section == "balance" else "income_statement",
                insurance_section=section, insurance_basis=basis,
                source=Source(filename=filename, page=page, bbox=tuple(rectangles[index]),
                              method=method, raw_cell=raw, document_hash=digest)))
    return result


def read_native_table(page, table, request, digest, scope):
    header = page.get_text(clip=(0, max(0, table.bbox[1] - 110), page.rect.width, table.bbox[1]))
    text = normalized_text(header)
    if not any(needle in text for needle in ("assurance vie", "assurance non vie", "assurances")):
        return None
    grid = table.extract()
    boxes = [row.cells for row in table.rows]
    if not grid:
        return []
    for label in range(min(4, len(grid[0]))):
        if not any(len(row) > label and normalized_text(row[label] or "") in METRICS for row in grid[1:]):
            continue
        candidates = []
        for depth in range(1, min(4, len(grid))):
            candidates.append(read_grid(grid, boxes, header_rows=depth, label_column=label,
                context=header, scope=scope, issuer=request.company.upper(), issuer_name=request.company_name,
                filename=request.document_id, digest=digest, page=page.number + 1,
                method="pymupdf_insurance_grid"))
        return max(candidates, key=len, default=[])
    return []


def read_ocr_grid(page, engine, grid, boxes, *, page_number, **metadata):
    """OCR only supplied numeric cell rectangles; headings are independently identified."""
    grid = [list(row) for row in grid]
    for row_index in range(metadata["header_rows"], len(grid)):
        if normalized_text(grid[row_index][metadata["label_column"]] or "") not in METRICS:
            continue
        for index in range(metadata["label_column"] + 1, len(grid[row_index])):
            if boxes[row_index][index]:
                grid[row_index][index], _ = engine.read_numeric_region(page, metadata["digest"], boxes[row_index][index])
    return read_grid(grid, boxes, **metadata, page=page_number, method="ocr_insurance_grid")
