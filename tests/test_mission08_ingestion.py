import hashlib
from contextlib import contextmanager
from pathlib import Path

import pymupdf

from app.ingestion import document_pipeline
from app.ingestion.ingestion_catalog import IngestionCatalog
from app.rag_backend.financial_ocr import OCRUnavailable


@contextmanager
def raises(exception):
    try:
        yield
    except exception:
        return
    raise AssertionError(f"Expected {exception.__name__}")


def native_pdf(path, pages):
    document = pymupdf.open()
    for content in pages:
        page = document.new_page()
        if content:
            page.insert_textbox(page.rect + (40, 40, -40, -40), content, fontsize=11)
    document.save(path)


def scanned_pdf(path, text="ETATS FINANCIERS CONSOLIDES 2024 EN TND"):
    source = pymupdf.open()
    page = source.new_page()
    page.insert_text((50, 100), text, fontsize=18)
    image = page.get_pixmap(dpi=150, alpha=False).tobytes("png")
    target = pymupdf.open()
    output = target.new_page()
    output.insert_image(output.rect, stream=image)
    target.save(path)


class FakeOCR:
    def __init__(self, text="ETATS FINANCIERS CONSOLIDES 2024 EN TND"):
        self.text = text

    def read(self, page, digest):
        words = []
        left = 10
        for token in self.text.split():
            words.append({"left": str(left), "width": str(max(10, len(token) * 7)),
                          "top": "10", "height": "12", "text": token})
            left += max(10, len(token) * 7) + 8
        return [words], False


def test_native_pdf_keeps_native_text(tmp_path):
    path = tmp_path / "ABC_etats-financiers-individuels-2024.pdf"
    native_pdf(path, ["ETATS FINANCIERS INDIVIDUELS 2024 EN TND\n" + "texte financier " * 30])
    digest, pages, classification = document_pipeline.extract_document_pages(path)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert pages[0]["extraction_method"] == "native"
    assert classification["financial_scope"] == "standalone"
    assert classification["scope_certified"] is False


def test_scanned_pdf_uses_selective_ocr(tmp_path):
    path = tmp_path / "ABC_scan.pdf"
    scanned_pdf(path)
    _, pages, classification = document_pipeline.extract_document_pages(
        path, ocr_factory=lambda: FakeOCR())
    assert pages[0]["extraction_method"] == "ocr"
    assert "2024" in pages[0]["text"]
    assert classification["financial_scope"] == "consolidated"


def test_mixed_pdf_and_blank_page(tmp_path):
    native = tmp_path / "native.pdf"
    scan = tmp_path / "scan.pdf"
    path = tmp_path / "mixed.pdf"
    native_pdf(native, ["Rapport annuel 2024 " + "contenu " * 50, ""])
    scanned_pdf(scan)
    combined = pymupdf.open(native)
    scanned = pymupdf.open(scan)
    combined.insert_pdf(scanned)
    combined.save(path)
    _, pages, _ = document_pipeline.extract_document_pages(path, ocr_factory=lambda: FakeOCR())
    assert [row["extraction_method"] for row in pages] == ["native", "native", "ocr"]
    assert pages[1]["text"] == ""


def test_ocr_unavailable_fails_without_changing_pdf(tmp_path):
    path = tmp_path / "scan.pdf"
    scanned_pdf(path)
    before = path.read_bytes()
    with raises(OCRUnavailable):
        document_pipeline.extract_document_pages(
            path, ocr_factory=lambda: (_ for _ in ()).throw(OCRUnavailable("missing")))
    assert path.read_bytes() == before


def test_ambiguous_classification_needs_review():
    result = document_pipeline.classify_document("Quelques informations sans identité.", "document.pdf")
    assert result["financial_scope"] == "unknown"
    assert result["classification_status"] == "needs_review"
    assert result["scope_certified"] is False


def test_standalone_and_consolidated_are_not_merged():
    standalone = document_pipeline.classify_document(
        "ETATS FINANCIERS INDIVIDUELS 2024 EN TND", "ABC_individuel.pdf")
    consolidated = document_pipeline.classify_document(
        "ETATS FINANCIERS CONSOLIDES 2024 EN TND", "ABC_consolide.pdf")
    assert standalone["financial_scope"] == "standalone"
    assert consolidated["financial_scope"] == "consolidated"
    assert standalone["financial_scope"] != consolidated["financial_scope"]


def test_catalog_idempotence_failure_and_resume(tmp_path):
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    catalog.initialize()
    digest = "a" * 64
    first = catalog.register(digest, "new.pdf", 2)
    second = catalog.register(digest, "new.pdf", 2)
    assert first["sha256"] == second["sha256"]
    catalog.transition(digest, "processing")
    catalog.transition(digest, "failed", error_code="OCRUnavailable")
    catalog.transition(digest, "processing")
    catalog.transition(digest, "indexed", chunks=3)
    assert catalog.get(digest)["chunks"] == 3
    assert [event["new_status"] for event in catalog.history(digest)] == [
        "registered", "processing", "failed", "processing", "indexed"]


def test_catalog_refuses_indexed_without_chunks(tmp_path):
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    catalog.initialize()
    digest = "b" * 64
    catalog.register(digest, "new.pdf", 1)
    catalog.transition(digest, "processing")
    with raises(ValueError):
        catalog.transition(digest, "indexed", chunks=0)


def test_already_indexed_catalog_record_is_terminal(tmp_path):
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    catalog.initialize()
    digest = "c" * 64
    catalog.register(digest, "indexed.pdf", 1)
    catalog.transition(digest, "processing")
    catalog.transition(digest, "indexed", chunks=2)
    same = catalog.register(digest, "indexed.pdf", 1)
    assert same["status"] == "indexed"
    assert same["chunks"] == 2
    with raises(ValueError):
        catalog.transition(digest, "processing")


def test_historical_inputs_unchanged():
    expected = document_pipeline.existing_documents()
    for filename, digest in expected.items():
        path = document_pipeline.RAG_INDEX.parent.parent / "documents" / filename
        assert document_pipeline.file_sha256(path) == digest


def test_unexpected_ingestion_failure_is_logged_not_leaked(monkeypatch, caplog):
    import pytest
    from fastapi import HTTPException

    from app.ingestion import ingestion_admin_api

    def broken(_path, *, dry_run):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(ingestion_admin_api, "authorized_document", lambda name: Path(name))
    monkeypatch.setattr(ingestion_admin_api.ingestion_service, "ingest_document", broken)
    with caplog.at_level("ERROR", logger="app.ingestion.ingestion_admin_api"):
        with pytest.raises(HTTPException) as raised:
            ingestion_admin_api.execute_ingestion("report.pdf", dry_run=True)
    assert raised.value.status_code == 503 and "internal detail" not in raised.value.detail
    assert "internal detail" in caplog.text
