"""Local native/OCR page extraction: the justified fallback when Collector Pro has no
usable text for a document. Read-only on the original file."""

import hashlib
from pathlib import Path

import pymupdf


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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


def extract_document_pages(path, *, ocr_factory, workers=1, ocr_empty_native=False, only_pages=None):
    """Deterministic native/OCR extraction of a PDF, page by page.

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
                reader = ocr_factory()
            row["extraction_method"] = "ocr"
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
    return results


def _ocr_text(lines):
    from app.ingestion.ocr import lines_to_text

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
