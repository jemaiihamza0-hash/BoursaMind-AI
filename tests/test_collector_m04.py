"""M04: Collector-first consumption. No download while Collector extracts, Collector text
before any local work, local fallback only when justified, stable catalog scope."""
import json

import chromadb
import httpx
import pytest

from app.ingestion import collector_sync
from app.ingestion.collector_sync import CollectorSync, consume_requests, digest
from app.ingestion.catalog import IngestionCatalog
from tests.test_collector_m03 import pdf_bytes, statuses, vector

CONFIG = {"provider": {"id": "collector-pro", "trusted": True},
          "scope": {"kinds": ["pdf", "txt", "html", "docx", "xlsx"]}}


class Collector:
    """In-memory Collector Pro: documents, versions, extraction state and the change journal."""

    def __init__(self):
        self.documents, self.texts, self.files, self.requests, self.events = {}, {}, {}, [], []

    def add(self, ident, raw, kind="pdf", status="done", pages=None, declared=True, version="v1"):
        meta = dict(id=ident, source_id="source", url=f"https://fixture.invalid/{ident}.{kind}", kind=kind,
                    version_id=version, sha256=digest(raw), size=len(raw), extraction_status=status, title=ident)
        self.documents[ident], self.files[ident] = meta, raw
        self.texts.pop(ident, None)
        if pages is not None:
            self.extracted(ident, pages, status, declared)
        self.events.append({"document_id": ident, "version_id": version, "event": "document.updated"})
        return meta

    def extracted(self, ident, pages, status="done", declared=True):
        """Collector finishes extracting: text served, status updated, event emitted."""
        meta = self.documents[ident]
        payload = {"document_id": ident, "version_id": meta["version_id"], "status": status,
                   "text": "\n\n".join(page["text"] for page in pages), "pages": pages}
        if declared and meta["kind"] == "pdf":
            payload["metadata"] = {"pages": len(pages)}
        self.texts[ident] = json.dumps(payload).encode()
        meta["extraction_status"] = status
        self.events.append({"document_id": ident, "version_id": meta["version_id"], "event": "document.extracted"})

    def __call__(self, request):
        path = request.url.path
        self.requests.append(path)
        if path == "/api/documents":
            items = list(self.documents.values())
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            return httpx.Response(200, json={"total": len(items), "items": items[offset:offset + limit]})
        if path == "/api/changes":
            cursor = int(request.url.params["cursor"])
            items = [dict(event, cursor=i + 1) for i, event in enumerate(self.events) if i + 1 > cursor][:20]
            return httpx.Response(200, json={"items": items, "next_cursor": items[-1]["cursor"] if items else cursor})
        ident = path.split("/")[3]
        if path.endswith("/file"):
            return httpx.Response(200, content=self.files[ident])
        if path.endswith("/text"):
            if ident not in self.texts:
                return httpx.Response(409, json={"detail": "Texte non disponible"})
            return httpx.Response(200, content=self.texts[ident])
        return httpx.Response(200, json=self.documents[ident])

    def count(self, suffix):
        return sum(path.endswith(suffix) for path in self.requests)


@pytest.fixture
def world(tmp_path):
    api = Collector()
    http = httpx.Client(transport=httpx.MockTransport(api))
    sync = CollectorSync(IngestionCatalog(tmp_path / "catalog.sqlite"),
                         chromadb.PersistentClient(path=str(tmp_path / "vectors")),
                         "https://fixture.invalid", http, CONFIG, vector, ocr_cache=tmp_path / "ocr")
    yield api, sync
    http.close()


def attempt(sync, ident):
    with sync.catalog.connect() as db:
        row = db.execute("SELECT detail FROM collector_attempts WHERE document=?", (ident,)).fetchone()
    return json.loads(row[0]) if row else None


def test_pending_extraction_waits_for_collector_event_without_any_download(world):
    api, sync = world
    raw = pdf_bytes(["Rapport annuel de la banque " * 20, "Bilan consolide " * 20])
    api.add("doc", raw, status="pending")
    sync.sync_once()
    assert statuses(sync) == {"doc": "awaiting_extraction"}
    assert api.count("/file") == 0 and api.count("/text") == 0
    assert sync.status()["awaiting_extraction"]["versions"] == 1
    # Collector finishes: its event triggers processing from Collector's text only.
    api.extracted("doc", [{"page": 1, "text": "Rapport annuel de la banque " * 20},
                          {"page": 2, "text": "Bilan consolide " * 20}])
    sync.sync_once()
    assert statuses(sync) == {"doc": "published"}
    assert api.count("/file") == 0  # page count stated by Collector: the original is not needed
    evidence = attempt(sync, "doc")
    assert evidence["source"] == "collector" and evidence["downloaded"] is False
    assert sync.status()["awaiting_extraction"]["versions"] == 0


def test_wait_budget_expiry_falls_back_to_local_extraction_with_its_reason(world, monkeypatch):
    api, sync = world
    raw = pdf_bytes(["Etats financiers de la societe " * 20])
    api.add("doc", raw, status="processing")
    sync.sync_once()
    assert statuses(sync) == {"doc": "awaiting_extraction"}
    monkeypatch.setattr(collector_sync, "EXTRACTION_WAIT", 0)
    sync.inventory()
    sync.reconcile()
    assert statuses(sync) == {"doc": "published"}
    evidence = attempt(sync, "doc")
    assert evidence["source"] == "local" and evidence["fallback_reason"] == "extraction_wait_expired"


def test_published_version_stays_searchable_while_its_successor_is_extracted(world):
    api, sync = world
    api.add("doc", b"First version of a documentary text, long enough to be indexed.", kind="txt",
            pages=[{"page": None, "text": "First version of a documentary text, long enough to be indexed."}])
    sync.sync_once()
    assert statuses(sync) == {"doc": "published"}
    api.add("doc", b"Second version, not yet extracted by Collector Pro at all here.", kind="txt",
            status="pending", version="v2")
    sync.sync_once()
    assert statuses(sync) == {"doc": "published"}
    assert sync.search("version")[0]["version"] == "v1"


def test_needs_ocr_reuses_collector_text_and_reads_only_unread_pages_locally(world):
    api, sync = world
    raw = pdf_bytes(["Produit net bancaire et resultat net " * 10, "Total du bilan et capitaux propres " * 10])
    api.add("doc", raw, status="needs_ocr",
            pages=[{"page": 1, "text": "Produit net bancaire (texte Collector) " * 10},
                   {"page": 2, "text": "", "ocr_reason": "sparse"}])
    sync.sync_once()
    assert statuses(sync) == {"doc": "published"}
    methods = {hit["page"]: hit["method"] for hit in sync.search("bilan", limit=10)}
    assert methods == {1: "collector", 2: "native"}
    assert attempt(sync, "doc")["source"] == "collector+local"


def test_unstated_pdf_page_count_is_verified_on_the_original(world):
    api, sync = world
    raw = pdf_bytes(["Rapport de gestion " * 20, "Perspectives " * 20])
    api.add("doc", raw, pages=[{"page": 1, "text": "Rapport de gestion " * 20}], declared=False)
    sync.sync_once()
    # Collector served one page for a two-page original: its text is not trusted.
    assert api.count("/file") == 1
    assert attempt(sync, "doc")["source"] == "local"
    assert attempt(sync, "doc")["fallback_reason"] == "text_page_count"


def test_control_characters_are_removed_from_collector_text(world):
    api, sync = world
    text = "Rapport\x00 du conseil d'administration\x07 sur l'exercice 2025 et ses perspectives."
    api.add("doc", text.encode(), kind="docx", pages=[{"page": None, "text": text}])
    sync.sync_once()
    assert statuses(sync) == {"doc": "published"}
    assert api.count("/file") == 0  # a docx is consumed from Collector's text, never parsed locally
    hit = sync.search("rapport du conseil")[0]
    assert "\x00" not in hit["text"] and "\x07" not in hit["text"]


def test_catalog_scope_follows_the_configured_key_not_the_url(tmp_path):
    keyed = dict(CONFIG, provider=dict(CONFIG["provider"], scope_key="http://127.0.0.1:18481"))
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    tunnel = CollectorSync(catalog, None, "http://127.0.0.1:18481", None, CONFIG, vector)
    docker = CollectorSync(catalog, None, "http://collector-api:8000", None, keyed, vector)
    assert docker.scope == tunnel.scope


def test_admin_requests_are_consumed_once_in_order(world, tmp_path):
    api, sync = world
    api.add("doc", b"A documentary text long enough to be indexed by the corpus.", kind="txt",
            pages=[{"page": None, "text": "A documentary text long enough to be indexed by the corpus."}])
    sync.inventory()
    sync.reconcile()
    queue = tmp_path / "requests"
    queue.mkdir()
    (queue / "1-doc.json").write_text(json.dumps({"document": "doc", "action": "reprocess"}))
    (queue / "2-bad.json").write_text(json.dumps({"document": "unknown", "action": "reprocess"}))
    texts = api.count("/text")
    assert consume_requests(sync, queue) == 2
    assert api.count("/text") == texts + 1
    assert not list(queue.iterdir())


def test_change_journal_replay_is_idempotent(world):
    api, sync = world
    api.add("doc", b"Indexed once, replayed twice: identical passages and no new download.", kind="txt",
            pages=[{"page": None, "text": "Indexed once, replayed twice: identical passages and no new download."}])
    sync.sync_once()
    passages = sync.corpus().count()
    with sync.catalog.connect() as db:
        db.execute("UPDATE collector_checkpoint SET cursor=0")
    sync.sync_once()
    assert sync.corpus().count() == passages
    assert statuses(sync) == {"doc": "published"}
