
"""Document ingestion admission and preflight inspection.

Read-only. Does not change original documents, SQLite, or ChromaDB.
"""

import hashlib
import json
import re
import unicodedata
from pathlib import Path

import pymupdf

from app.config import LAKE_ROOT, PROJECT_ROOT, RAG_INDEX

OCR_CACHE = LAKE_ROOT / "bvmt_ocr_cache"
TESSDATA = PROJECT_ROOT / "app" / "tessdata"


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def existing_documents():
    """Return hashes recorded in the historical RAG index."""
    index = json.loads(RAG_INDEX.read_text(encoding="utf-8-sig"))
    return dict(index["document_hashes"])


def _clean(value):
    value = unicodedata.normalize("NFKD", value.lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(
        char for char in value if not unicodedata.combining(char)
    )).split())


def _image_coverage(page):
    """Union coverage of substantial raster regions (logos do not trigger OCR)."""
    bounds = page.rect
    rectangles = []
    for image in page.get_image_info():
        rect = pymupdf.Rect(image["bbox"]) & bounds
        if (rect.width >= bounds.width * .35 and rect.height >= bounds.height * .04
                and image["width"] >= 250 and image["height"] >= 100):
            rectangles.append(rect)
    edges = sorted({x for rect in rectangles for x in (rect.x0, rect.x1)})
    area = 0.0
    for left, right in zip(edges, edges[1:]):
        intervals = sorted((r.y0, r.y1) for r in rectangles if r.x0 <= left < r.x1)
        bottom = 0.0
        for start, end in intervals:
            area += (right - left) * max(0, end - max(start, bottom))
            bottom = max(bottom, end)
    return area / abs(bounds) if abs(bounds) else 0.0


def _scan_candidate(coverage, characters):
    return (coverage >= .25 and characters < 200) or (coverage >= .45 and characters < 700)


def classify_document(text, filename=""):
    """Conservative document identity; uncertainty is explicit and never certified."""
    sample = _clean(filename + "\n" + text[:30000])
    consolidated = bool(re.search(r"\b(?:consolide|consolides|consolidated)\b", sample))
    standalone = bool(re.search(r"\b(?:individuel|individuels|standalone|separes|separate)\b", sample))
    scope = "unknown" if consolidated == standalone else ("consolidated" if consolidated else "standalone")
    annual = bool(re.search(r"\b(?:rapport annuel|annual report)\b", sample))
    statements = bool(re.search(r"\b(?:etats financiers|financial statements)\b", sample))
    document_type = "unknown"
    if annual and not statements:
        document_type = "annual_report"
    elif statements and not annual:
        document_type = "financial_statements"
    elif annual and statements:
        document_type = "annual_report"
    years = sorted(set(re.findall(r"\b(?:19|20)\d{2}\b", sample)))
    fiscal_year = years[-1] if len(years) == 1 else "unknown"
    dates = sorted(set(re.findall(r"\b(?:31 12|30 06|30 09|31 03) (?:19|20)\d{2}\b", sample)))
    period = dates[-1].replace(" ", "-") if len(dates) == 1 else "unknown"
    currencies = set()
    if re.search(r"\b(?:tnd|dt|dinar tunisien|dinars tunisiens)\b", sample):
        currencies.add("TND")
    if re.search(r"\beur(?:o|os)?\b", sample):
        currencies.add("EUR")
    currency = next(iter(currencies)) if len(currencies) == 1 else "unknown"
    # Company names are not guessed from arbitrary prose. A filename token is only
    # accepted when it is a short ticker-like prefix.
    match = re.match(r"([A-Za-z]{2,8})(?:[-_ ])", filename)
    company = match.group(1).upper() if match else "unknown"
    ambiguous = scope == "unknown" or document_type == "unknown" or fiscal_year == "unknown"
    return {"company": company, "fiscal_year": fiscal_year, "document_type": document_type,
            "financial_scope": scope, "period": period, "currency": currency,
            "scope_certified": False, "classification_status": "needs_review" if ambiguous else "classified"}


def extract_document_pages(path, *, ocr_factory=None, workers=1, ocr_empty_native=False, only_pages=None):
    """Single deterministic native/OCR extraction used by indexing and verification.

    workers > 1 recognizes OCR pages concurrently (rendering stays in this thread);
    the output is identical to sequential extraction. ocr_empty_native also sends pages
    without any native text to OCR: scans split into image strips escape the coverage
    heuristic. only_pages (1-based numbers) limits extraction to those pages."""
    from concurrent.futures import ThreadPoolExecutor

    path = Path(path).resolve()
    digest = file_sha256(path)
    results = []
    pending = []
    reader = None
    with pymupdf.open(path) as document, ThreadPoolExecutor(max(1, workers)) as pool:
        for index, page in enumerate(document):
            if only_pages is not None and index + 1 not in only_pages:
                continue
            native = page.get_text("text", sort=True)
            normalized = " ".join(native.split())
            coverage = _image_coverage(page)
            candidate = _scan_candidate(coverage, len(normalized))
            row = {"page": index + 1, "pdf_page_index": index, "text": native,
                   "extraction_method": "native", "ocr_cache_hit": False,
                   "image_coverage": round(coverage, 4), "ocr_candidate": candidate}
            results.append(row)
            if not (candidate or ocr_empty_native and not normalized):
                continue
            if reader is None:
                if ocr_factory is None:
                    from app.rag_backend.financial_ocr import LocalOCR
                    ocr_factory = lambda: LocalOCR(TESSDATA, OCR_CACHE)
                reader = ocr_factory()
            row["extraction_method"] = "ocr"
            if not hasattr(reader, "recognize"):  # minimal readers expose read() only
                lines, row["ocr_cache_hit"] = reader.read(page, digest)
                row["text"] = _ocr_text(lines)
                continue
            lines = reader.cached(index + 1, digest)
            if lines is not None:
                row["text"], row["ocr_cache_hit"] = _ocr_text(lines), True
                continue
            images = reader.render(page)
            pending.append((row, pool.submit(reader.recognize, index + 1, digest, images)))
            # Bound rendered images held in memory.
            if len(pending) >= 2 * max(1, workers):
                _drain(pending, keep=max(1, workers))
        _drain(pending, keep=0)
    if file_sha256(path) != digest:
        raise ValueError("Document changed during extraction")
    classification = classify_document("\n".join(row["text"] for row in results), path.name)
    return digest, results, classification


def _ocr_text(lines):
    from app.rag_backend.financial_ocr import lines_to_text

    return lines_to_text(lines)


def _drain(pending, keep):
    """Collect the oldest OCR results until at most `keep` remain in flight.
    The first failure (timeout, engine error) propagates after cancelling the rest."""
    try:
        while len(pending) > keep:
            row, future = pending.pop(0)
            row["text"] = _ocr_text(future.result())
    except BaseException:
        for _, future in pending:
            future.cancel()
        pending.clear()
        raise


def inspect_document(path):
    """Identify content, possible OCR needs and document integrity."""
    path = Path(path).resolve()

    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("A valid PDF file is required")
    with path.open("rb") as stream:
        if not stream.read(8).startswith(b"%PDF-"):
            raise ValueError("Invalid PDF header")

    digest_before = file_sha256(path)
    known = existing_documents()

    if path.name in known and known[path.name] != digest_before:
        raise ValueError("Filename collision with an existing document")

    duplicates = sorted(
        filename for filename, digest in known.items()
        if digest == digest_before
    )

    pages = []
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.is_repaired or not len(pdf):
            raise ValueError("Invalid PDF")

        if pdf.needs_pass:
            raise ValueError("Password-protected PDF")

        for index, page in enumerate(pdf):
            text = " ".join(page.get_text("text").split())
            coverage = _image_coverage(page)

            short = len(text) < 200

            pages.append({
                "pdf_page_index": index,
                "source_page": index + 1,
                "text_characters": len(text),
                "image_coverage": round(coverage, 4),
                "ocr_candidate": _scan_candidate(coverage, len(text)),
                "short_text_review": short and not _scan_candidate(coverage, len(text)),
            })

    digest_after = file_sha256(path)
    if digest_before != digest_after:
        raise ValueError("Document changed during inspection")

    ocr_pages = [
        p["pdf_page_index"]
        for p in pages if p["ocr_candidate"]
    ]

    review_pages = [
        p["pdf_page_index"]
        for p in pages if p["short_text_review"]
    ]

    if duplicates:
        status = "already_known"
    else:
        status = "ready_for_indexing"

    return {
        "schema_version": 1,
        "filename": path.name,
        "sha256": digest_before,
        "page_count": len(pages),
        "status": status,
        "duplicate_of": duplicates,
        "ocr_candidate_pages": ocr_pages,
        "short_text_review_pages": review_pages,
        "financial_scope": "unknown",
        "scope_certified": False,
        "pages": pages,
    }
