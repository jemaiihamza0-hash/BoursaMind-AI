"""M03: Collector text reuse, OCR economy, single-corpus vectors, resumable reconciliation."""
import json
import shutil
import subprocess

import chromadb
import httpx
import pymupdf
import pytest

from app.ingestion import collector_sync
from app.ingestion.collector_sync import CORPUS, CollectorSync, Quarantine, digest, priority
from app.ingestion.ingestion_catalog import IngestionCatalog

CONFIG = {"provider": {"id": "collector-pro", "trusted": True},
          "scope": {"kinds": ["pdf", "txt", "html", "xlsx"]}}
TESSERACT = shutil.which("tesseract") or shutil.which("C:/Program Files/Tesseract-OCR/tesseract.exe")


def vector(texts):
    return [[1.0] + [0.0] * 1023 for _ in texts]


def pdf_bytes(pages):
    document = pymupdf.open()
    for content in pages:
        page = document.new_page()
        if content:
            page.insert_textbox(page.rect + (40, 40, -40, -40), content, fontsize=11)
    return document.tobytes()


def scanned_bytes(texts):
    document = pymupdf.open()
    for text in texts:
        source = pymupdf.open()
        page = source.new_page()
        page.insert_textbox(page.rect + (50, 80, -50, -80), text, fontsize=14)
        image = page.get_pixmap(dpi=150, alpha=False).tobytes("png")
        target = document.new_page()
        target.insert_image(target.rect, stream=image)
    return document.tobytes()


class Collector:
    """In-memory Collector Pro API with request accounting."""

    def __init__(self):
        self.documents, self.texts, self.files, self.requests = {}, {}, {}, []

    def add(self, ident, raw, kind="pdf", status="done", pages=None, url=None):
        meta = dict(id=ident, source_id="source", url=url or f"https://fixture.invalid/{ident}",
                    kind=kind, version_id="v1", sha256=digest(raw), size=len(raw),
                    extraction_status=status, title=ident)
        if pages is not None:
            payload = json.dumps({"document_id": ident, "version_id": "v1", "status": "done",
                                  "text": "\n\n".join(page["text"] for page in pages),
                                  "pages": pages}).encode()
            meta["extracted_text_sha256"] = digest(payload)
            self.texts[ident] = payload
        self.documents[ident], self.files[ident] = meta, raw
        return meta

    def __call__(self, request):
        path = request.url.path
        self.requests.append(path)
        if path == "/api/documents":
            items = list(self.documents.values())
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            return httpx.Response(200, json={"total": len(items), "items": items[offset:offset + limit]})
        if path == "/api/changes":
            return httpx.Response(200, json={"items": [], "next_cursor": int(request.url.params["cursor"])})
        ident = path.split("/")[3]
        if path.endswith("/file"):
            return httpx.Response(200, content=self.files[ident])
        if path.endswith("/text"):
            return httpx.Response(200, content=self.texts[ident]) if ident in self.texts else httpx.Response(404)
        return httpx.Response(200, json=self.documents[ident])


@pytest.fixture
def world(tmp_path):
    api = Collector()
    http = httpx.Client(transport=httpx.MockTransport(api))
    sync = CollectorSync(IngestionCatalog(tmp_path / "catalog.sqlite"),
                         chromadb.PersistentClient(path=str(tmp_path / "vectors")),
                         "https://fixture.invalid", http, CONFIG, vector,
                         ocr_cache=tmp_path / "ocr", ocr_workers=2)
    yield api, sync
    http.close()


def statuses(sync):
    with sync.catalog.connect() as db:
        return dict(db.execute("SELECT document,status FROM collector_documents"))


def test_collector_text_gap_is_filled_locally_for_that_page_only(world):
    api, sync = world
    raw = pdf_bytes(["Page one native text " * 10, "Bilan consolide de la banque " * 10])
    api.add("doc", raw, pages=[{"page": 1, "text": "Collector page one " * 10}, {"page": 2, "text": ""}])
    sync.inventory()
    sync.reconcile()
    assert statuses(sync) == {"doc": "published"}
    methods = {hit["page"]: hit["method"] for hit in sync.search("bilan", limit=10)}
    assert methods == {1: "collector", 2: "native"}


def test_unchanged_versions_are_not_downloaded_again(world):
    api, sync = world
    api.add("doc", b"A documentary text long enough to be indexed by the corpus.", kind="txt")
    api.add("rss", b"<rss>short</rss>", kind="html")
    sync.inventory()
    sync.reconcile()
    assert statuses(sync) == {"doc": "published", "rss": "quarantined:insufficient_text"}
    downloads = api.requests.count("/api/documents/doc/file")
    assert sync.reconcile(force=False)["completed"]
    metadata = api.requests.count("/api/documents/doc")
    with sync.catalog.connect() as db:  # new Collector events are sync_once's work, not a new pass
        db.execute("INSERT OR REPLACE INTO collector_checkpoint VALUES (?,?)", (sync.scope, 7))
    assert sync.reconcile() == {"processed": 0, "offset": 2, "total": 2, "completed": True}
    assert api.requests.count("/api/documents/doc") == metadata
    assert api.requests.count("/api/documents/doc/file") == downloads
    assert api.requests.count("/api/documents/rss/file") == 1
    sync.reconcile(force=True)
    assert api.requests.count("/api/documents/doc/file") == downloads + 1


def test_deterministic_quarantine_is_retried_when_the_pipeline_changes(world, monkeypatch):
    api, sync = world
    api.add("rss", b"<rss>short</rss>", kind="html")
    sync.inventory()
    sync.reconcile()
    monkeypatch.setattr(collector_sync, "PIPELINE", "next")
    sync.reconcile()
    assert api.requests.count("/api/documents/rss/file") == 2
    with sync.catalog.connect() as db:
        pipeline, detail = db.execute("SELECT pipeline,detail FROM collector_attempts").fetchone()
    assert pipeline == "next" and json.loads(detail)["quarantine"] == {"chunks": 0}


def test_malformed_original_is_isolated_and_reconcile_continues(world):
    api, sync = world
    api.add("broken", b"%PDF-1.7 not really a pdf", status="needs_ocr")
    api.add("doc", b"A documentary text long enough to be indexed by the corpus.", kind="txt")
    sync.inventory()
    assert sync.reconcile()["completed"]
    assert statuses(sync) == {"broken": "quarantined:extraction_failed", "doc": "published"}


def test_xlsx_uses_collector_text_per_sheet(world):
    api, sync = world
    api.add("book", b"PK\x03\x04 workbook bytes", kind="xlsx",
            pages=[{"page": 1, "text": "Indicateurs trimestriels des banques cotees 2025 " * 3},
                   {"page": 2, "text": ""}])
    sync.inventory()
    sync.reconcile()
    assert statuses(sync) == {"book": "published"}
    assert [hit["method"] for hit in sync.search("indicateurs")] == ["collector"]


def test_legacy_collections_are_consolidated_without_reembedding(world):
    api, sync = world
    raw = b"Legacy documentary text that was embedded before the single corpus existed."
    meta = api.add("doc", raw, kind="txt")
    sync.inventory()
    sync.reconcile()
    name = statuses(sync) and sync.vectors.get_collection(CORPUS).get(include=["metadatas"])["metadatas"][0]["content"]
    # Rebuild the pre-M03 layout: one collection per content, no corpus.
    stored = sync.vectors.get_collection(CORPUS).get(include=["embeddings", "documents", "metadatas"])
    sync.vectors.delete_collection(CORPUS)
    sync._corpus = None
    legacy = sync.vectors.create_collection(name, configuration={"hnsw": {"space": "cosine"}})
    legacy.add(ids=[key.split(":", 1)[1] for key in stored["ids"]], embeddings=stored["embeddings"],
               documents=stored["documents"],
               metadatas=[{k: v for k, v in m.items() if k != "content"} for m in stored["metadatas"]])
    sync.embed = lambda texts: pytest.fail("consolidation must not re-embed") if len(texts) > 1 else vector(texts)
    assert sync.consolidate(prune=True) == {"collections": 1, "chunks_copied": len(stored["ids"]),
                                            "already_present": 0, "pruned": 1}
    assert [c.name for c in sync.vectors.list_collections()] == [CORPUS]
    assert sync.search("legacy")[0]["sha256"] == meta["sha256"]


def test_search_scales_beyond_the_former_index_cache(world):
    api, sync = world
    for index in range(450):  # former limit: 409 cached HNSW indexes, one per document
        api.add(f"doc{index:03d}", f"Document {index} du corpus documentaire de reference.".encode(), kind="txt")
    sync.inventory()
    sync.reconcile(batch_size=50)
    assert len(sync.vectors.list_collections()) == 1
    for _ in range(3):
        assert len(sync.search("corpus")) == 5


def test_priority_puts_bank_financial_reports_first():
    urls = ["https://x/news.html", "https://x/rapport_annuel_2025_cellcom.pdf",
            "https://x/files/amen_bank_efd311225_0.pdf", "https://x/guide.pdf"]
    kinds = ["html", "pdf", "pdf", "pdf"]
    ranked = sorted(zip(urls, kinds), key=lambda pair: priority({"url": pair[0], "kind": pair[1]}))
    assert [url.rsplit("/", 1)[1] for url, _ in ranked] == [
        "amen_bank_efd311225_0.pdf", "rapport_annuel_2025_cellcom.pdf", "guide.pdf", "news.html"]


def test_mostly_blank_pdf_is_quarantined_as_incomplete(monkeypatch):
    pages = [{"page": n, "text": "" if n > 1 else "texte"} for n in range(1, 4)]
    monkeypatch.setattr(collector_sync, "pdf_pages", lambda *args, **kwargs: pages)
    with pytest.raises(Quarantine) as caught:
        collector_sync.extract("pdf", b"raw")
    assert caught.value.args == ("extraction_incomplete", {"pages": 3, "blank_pages": [2, 3]})


@pytest.mark.skipif(not TESSERACT, reason="Tesseract not installed")
def test_parallel_ocr_matches_sequential_and_uses_the_cache(tmp_path):
    raw = scanned_bytes([f"ETATS FINANCIERS {year} BANQUE TOTAL DES ACTIFS {year * 3}" for year in (2023, 2024, 2025)]
                        + [""])  # a genuinely blank scanned page is tolerated
    sequential = collector_sync.extract("pdf", raw, tmp_path / "a", 1)
    parallel = collector_sync.extract("pdf", raw, tmp_path / "b", 3)
    assert [p["text"] for p in sequential] == [p["text"] for p in parallel]
    assert "2024" in parallel[1]["text"] and parallel[3]["text"] == ""
    assert {p["extraction_method"] for p in parallel} == {"ocr"}
    cached = collector_sync.extract("pdf", raw, tmp_path / "b", 3)
    assert cached == parallel  # content key stable across cache hits


@pytest.mark.skipif(not TESSERACT, reason="Tesseract not installed")
def test_ocr_timeout_retries_once_at_lower_resolution(tmp_path, monkeypatch):
    from app.rag_backend import financial_ocr

    calls = []
    original = financial_ocr.LocalOCR._tesseract

    def flaky(self, image, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(["tesseract"], timeout)
        return original(self, image, timeout)

    monkeypatch.setattr(financial_ocr.LocalOCR, "_tesseract", flaky)
    pages = collector_sync.extract("pdf", scanned_bytes(["RAPPORT ANNUEL 2025 BANQUE"]), tmp_path, 1)
    assert calls == [financial_ocr.PAGE_TIMEOUT, financial_ocr.FALLBACK_TIMEOUT]
    assert "2025" in pages[0]["text"]


def test_isolated_extraction_matches_direct_and_is_killed_past_its_deadline(tmp_path):
    from app.ingestion.extract_job import ExtractionIsolated, run_isolated

    raw = pdf_bytes(["Rapport annuel 2025 de la banque " * 20, "Bilan consolide " * 20])
    assert run_isolated("pdf", raw, timeout=120) == collector_sync.extract("pdf", raw)
    with pytest.raises(ExtractionIsolated) as caught:
        run_isolated("pdf", raw, timeout=0.05)
    assert caught.value.args == ("extraction_timeout", {"seconds": 0.05})


def test_network_failure_during_extraction_is_retried_not_quarantined(world):
    api, sync = world
    raw = pdf_bytes(["Texte natif du rapport " * 10])
    api.add("doc", raw, pages=[{"page": 1, "text": "Texte Collector " * 10}])
    sync.inventory()
    original = api.__call__

    def broken(request):
        if request.url.path.endswith("/text"):
            raise httpx.ConnectError("tunnel closed")
        return original(request)

    sync.http._transport = httpx.MockTransport(broken)
    with pytest.raises(httpx.ConnectError):
        sync.reconcile()
    assert sync.note_failure(httpx.ConnectError("tunnel closed")) is None  # outage: not counted
    assert statuses(sync) == {}
    sync.http._transport = httpx.MockTransport(original)
    sync.reconcile()
    assert statuses(sync) == {"doc": "published"}


def test_repeated_processing_failure_is_isolated_after_bounded_attempts(world, monkeypatch):
    api, sync = world
    api.add("doc", b"A documentary text long enough to be indexed by the corpus.", kind="txt")
    sync.inventory()
    sync.embed = lambda texts: (_ for _ in ()).throw(RuntimeError("embedding model crashed"))
    for attempt in range(1, collector_sync.MAX_ATTEMPTS + 1):
        with pytest.raises(RuntimeError):
            sync.reconcile()
        assert sync.note_failure(RuntimeError("embedding model crashed")) == attempt
    sync.reconcile()  # the pipeline moves on: the document is isolated persistently
    assert statuses(sync) == {"doc": "quarantined:processing_failed"}
    with sync.catalog.connect() as db:
        detail = json.loads(db.execute("SELECT detail FROM collector_attempts").fetchone()[0])
    assert detail["quarantine"]["attempts"] == collector_sync.MAX_ATTEMPTS


def test_collector_ocr_text_is_used_and_former_local_index_is_refreshed_once(world, monkeypatch):
    """`ocr_review` (former Collector status for text layer + OCR of blank pages) is Collector text;
    a document indexed locally before that is re-indexed from it once."""
    api, sync = world
    raw = pdf_bytes(["Etats financiers de la banque " * 10, ""])
    api.add("ar", raw, status="ocr_review",
            pages=[{"page": 1, "text": "النتيجة الصافية للسنة المحاسبية 1 345 413 " * 5},
                   {"page": 2, "text": "تقرير مراقبي الحسابات " * 10}])
    sync.inventory()
    sync.reconcile()
    assert statuses(sync) == {"ar": "published"}
    assert {hit["method"] for hit in sync.search("النتيجة الصافية", limit=5)} == {"collector"}
    with sync.catalog.connect() as db:  # as indexed by the former pipeline
        db.execute("UPDATE collector_attempts SET pipeline='m03-2'")
    downloads = api.requests.count("/api/documents/ar/file")
    monkeypatch.setattr(collector_sync, "PIPELINE", "m03-next")
    sync.reconcile()
    assert api.requests.count("/api/documents/ar/file") == downloads + 1
    with sync.catalog.connect() as db:  # refreshed under the current pipeline: not again
        assert sync.unchanged(db, "ar", api.documents["ar"], "v1")[0] == "published"


def test_catalog_readers_are_not_blocked_by_a_writer(tmp_path):
    import sqlite3

    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    with catalog.connect() as db:
        db.execute("CREATE TABLE t(x)")
    with catalog.connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50000)])
        reader = sqlite3.connect(f"file:{(tmp_path / 'catalog.sqlite').as_posix()}?mode=ro", uri=True, timeout=0.1)
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert reader.execute("SELECT count(*) FROM t").fetchone()[0] == 0
        reader.close()


def test_worker_waits_for_an_interactive_question_but_never_beyond_its_bound(tmp_path):
    import time

    from app.ingestion.collector_sync import InteractivePriority

    signal = InteractivePriority(tmp_path / "interactive.priority")
    started = time.monotonic()
    signal.wait(limit=5)
    assert time.monotonic() - started < 0.2  # nobody waiting: no delay
    signal.busy(60)
    started = time.monotonic()
    signal.wait(limit=0.6)
    assert 0.5 < time.monotonic() - started < 2  # bounded: the import always progresses
    signal.release()
    started = time.monotonic()
    signal.wait(limit=5)
    assert time.monotonic() - started < 0.5
