"""Collector Pro -> BoursaMind AI synchronization (the only ingestion path).

Collector Pro collects and extracts; this worker consumes its change journal (persistent
cursor, every event processed in order inside the checkpoint transaction), its metadata and
its extracted text, and publishes passages into one vector collection.

- A version Collector is still extracting (pending/processing) is not downloaded: it waits as
  `awaiting_extraction` until Collector's `document.extracted` event, or until
  BOURSAMIND_EXTRACTION_WAIT elapses (then local extraction is the justified fallback).
- Collector's text comes first. The original file is downloaded only to verify a PDF's page
  count when Collector does not state it, to OCR pages Collector could not read, or for the
  local fallback (no usable Collector text).
- Checkpoints, reconcile offsets and attempts live in the catalog: an interrupted worker
  resumes where it stopped; contents are content-addressed, so replays are idempotent.
"""

import argparse
import asyncio
import csv
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from app.config import COLLECTOR_CONFIG, COLLECTOR_ROOT, PROTECTED_ROOTS, STORAGE_ROOT
from app.ingestion.local_extraction import extract_document_pages
from app.ingestion.catalog import IngestionCatalog
from app.ingestion.chunking import split_page
from app.retrieval.vector_store import open_persistent_client, store_lock

MODEL = "qwen3-embedding:0.6b"


def embed_texts(http, texts, base="http://127.0.0.1:11434"):
    response = http.post(f"{base.rstrip('/')}/api/embed", json={"model": MODEL, "input": texts})
    response.raise_for_status()
    vectors = response.json()["embeddings"]
    if len(vectors) != len(texts) or any(
            len(vector) != 1024 or not all(math.isfinite(x) for x in vector)
            for vector in vectors):
        raise ValueError("Invalid embedding response")
    return vectors


EMBED_BATCH = max(1, min(256, int(os.getenv("BOURSAMIND_EMBED_BATCH", "32"))))
INTERACTIVE_WAIT = float(os.getenv("BOURSAMIND_INTERACTIVE_WAIT", "30"))


class InteractivePriority:
    """Cross-process priority for user questions over background embedding, through one file:
    readers mark the time until which they are busy (its mtime), the worker waits for that time
    before an embedding batch, never longer than INTERACTIVE_WAIT, so imports always progress."""

    def __init__(self, path):
        self.path = Path(path)

    def busy(self, seconds):
        until = time.time() + seconds
        try:
            self.path.touch(exist_ok=True)
            os.utime(self.path, (until, until))
        except OSError:
            pass  # priority is an optimisation; a reader never fails because of it

    def release(self):
        self.busy(0)

    def wait(self, limit=INTERACTIVE_WAIT):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            try:
                if self.path.stat().st_mtime <= time.time():
                    return
            except OSError:
                return
            time.sleep(0.25)


# Every Collector content lives in one vector collection; `content` metadata ties each
# chunk to its immutable content key (the former per-document collection name).
CORPUS = "collector-corpus"
# Bump when extraction changes, so deterministic quarantines are retried once.
PIPELINE = "m04-1"
# Pipelines that already accepted Collector's OCR text (see unchanged()).
OCR_TEXT_PIPELINES = {"m03-3", PIPELINE}
# Collector statuses with usable text. `ocr_review`: read, low OCR confidence on some pages.
# `needs_ocr`: some pages unread; only those pages are read locally.
COLLECTOR_TEXT = {"done", "ocr_review", "needs_ocr"}
# Collector has not finished extracting this version yet: wait for its event.
AWAITING = {"pending", "processing"}
EXTRACTION_WAIT = int(os.getenv("BOURSAMIND_EXTRACTION_WAIT", "86400"))
MAX_TEXT_BYTES = 64 * 1024 * 1024
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DETERMINISTIC = {"extraction_failed", "extraction_incomplete", "insufficient_text",
                 "ocr_timeout", "ocr_failed", "extraction_timeout", "extraction_crashed",
                 "processing_failed"}
# Phase budgets (seconds). No single document may hold the pipeline longer than these.
EXTRACT_TIMEOUT = int(os.getenv("BOURSAMIND_EXTRACT_TIMEOUT", "900"))
DOWNLOAD_TIMEOUT = int(os.getenv("BOURSAMIND_DOWNLOAD_TIMEOUT", "600"))
# A document whose processing fails this many times (outside service outages) is isolated.
MAX_ATTEMPTS = int(os.getenv("BOURSAMIND_MAX_ATTEMPTS", "3"))
# A PDF is published when at least this share of its pages carries text; the
# rest must be genuinely blank after native extraction and OCR.
MIN_TEXT_PAGES = 0.5
OCR_WORKERS = max(1, min(8, int(os.getenv("BOURSAMIND_OCR_WORKERS", "0")) or (os.cpu_count() or 2) // 2))
BANKS = re.compile(r"(?<![a-z])(biat|bna|bh|stb|atb|ubci|uib|amen|attijari|btl|bte|btk|wifak|zitouna"
                   r"|baraka|qnb|citibank|bank|banque)(?![a-z])")
FINANCIAL = re.compile(r"etats?[-_ %20]*financiers|(?<![a-z])(efd|efc|efi|efs)(?![a-z])|rapport[-_ %20]*annuel"
                       r"|rapport[-_ %20]*de[-_ %20]*gestion|annual|bilan|financial|indicateurs")


def clean_text(text):
    """Without control characters (NUL and the like break storage and embeddings)."""
    return CONTROL.sub("", text)


class Quarantine(ValueError):
    """args: (reason, optional detail). The reason becomes the published status."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def priority(meta):
    """Financial and banking reports first; the sort is stable for resumption."""
    if meta is None:
        return 2
    text = ((meta.get("url") or "") + " " + (meta.get("title") or "")).lower()
    financial, bank = bool(FINANCIAL.search(text)), bool(BANKS.search(text))
    if financial and bank:
        return 0
    if financial:
        return 1
    return 2 if meta.get("kind") != "html" else 3


def pdf_pages(raw, ocr_cache=None, workers=1, only_pages=None):
    """Local native/OCR extraction. OCR results persist in ocr_cache (content digest +
    page + engine signature) so an interrupted or repeated document is not re-read."""
    from app.ingestion.ocr import LocalOCR

    with TemporaryDirectory() as directory:
        path = Path(directory) / "original.pdf"
        path.write_bytes(raw)
        cache = Path(ocr_cache) if ocr_cache else Path(directory) / "ocr"
        pages = extract_document_pages(
            path, ocr_factory=lambda: LocalOCR(None, cache, single_thread=workers > 1),
            workers=workers, ocr_empty_native=True, only_pages=only_pages)
    for page in pages:
        # Cache hits must not change the content key of an otherwise identical extraction.
        page["ocr_cache_hit"] = False
    return pages


def require_text_pages(pages):
    blank = [page.get("page") for page in pages if not page["text"].strip()]
    if not pages or len(blank) > len(pages) * (1 - MIN_TEXT_PAGES):
        raise Quarantine("extraction_incomplete", {"pages": len(pages), "blank_pages": blank[:50]})
    return blank


def extract(kind, raw, ocr_cache=None, workers=1):
    if kind == "pdf":
        pages = pdf_pages(raw, ocr_cache, workers)
        require_text_pages(pages)
        return pages
    text = raw.decode("utf-8-sig")
    if kind == "html":
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        for node in soup(["script", "style", "template", "noscript"]):
            node.decompose()
        for row in soup.find_all("tr"):
            row.replace_with(json.dumps([cell.get_text(" ", strip=True)
                                         for cell in row.find_all(["th", "td"])], ensure_ascii=False))
        text = soup.get_text("\n", strip=True)
    elif kind == "json":
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    elif kind == "csv":
        text = "\n".join(json.dumps(row, ensure_ascii=False)
                         for row in csv.reader(io.StringIO(text), strict=True))
    elif kind != "txt":
        raise ValueError("unsupported_kind")
    return [{"text": text, "extraction_method": kind}]


class CollectorSync:
    def __init__(self, catalog, vectors, collector, http, config, embed, ocr_cache=None, ocr_workers=1,
                 lock=nullcontext, reopen=None, isolate=False, healthy=lambda: True, priority=None):
        self.catalog, self.vectors, self.collector = catalog, vectors, collector
        self.http, self.config, self.embed = http, config, embed
        self.ocr_cache, self.ocr_workers = ocr_cache, ocr_workers
        # lock(): inter-process store lock; reopen(): fresh client for readers (see vector_store).
        self.lock, self.reopen = lock, reopen
        # isolate: run local extraction in a killable child process (the worker sets it).
        self.isolate = isolate
        # healthy(): local services (Ollama) reachable; failures during an outage are not
        # held against the document being processed (self.current).
        self.healthy, self.current = healthy, None
        # priority: InteractivePriority shared with the readers (the worker waits on it).
        self.priority = priority
        self._corpus = None
        # The catalog scope is keyed by a stable identifier of the Collector instance, not by
        # the URL used to reach it (a tunnel, a Docker network name...).
        self.scope = digest(((config or {}).get("provider", {}).get("scope_key") or collector).encode())
        self.metrics = {"downloaded": 0, "text_only": 0, "cleaned": 0, "indexed": 0,
                        "embedded": 0, "retries": 0, "awaiting": 0}

    def progress(self, phase, **details):
        counters = {"download_complete": "downloaded", "clean_complete": "cleaned",
                    "document_staged": "indexed", "watch_error": "retries",
                    "awaiting_extraction": "awaiting", "collector_text_only": "text_only"}
        if phase in counters:
            self.metrics[counters[phase]] += 1
        if phase == "embedding_complete":
            self.metrics["embedded"] += details.get("size", 0)
        event = {"event": "collector_progress", "at": time.time(),
                 "phase": phase, "metrics": dict(self.metrics), **details}
        print(json.dumps(event, ensure_ascii=True),
              file=sys.stderr, flush=True)
        target = self.catalog.database.parent / "sync_progress.json"
        temporary = target.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(event, ensure_ascii=True), encoding="utf-8")
            os.replace(temporary, target)
        except OSError:
            pass

    def initialize(self):
        self.catalog.initialize()
        with self.catalog.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS collector_checkpoint (
                scope TEXT PRIMARY KEY, cursor INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_documents (
                scope TEXT, document TEXT, version TEXT, status TEXT, collection TEXT,
                metadata TEXT, PRIMARY KEY(scope, document))""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_versions (
                scope TEXT, document TEXT, version TEXT, collection TEXT NOT NULL,
                metadata TEXT NOT NULL, PRIMARY KEY(scope, document, version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_restorations (
                scope TEXT, document TEXT, upstream_version TEXT, restored_version TEXT,
                PRIMARY KEY(scope, document))""")
            db.execute("""INSERT OR IGNORE INTO collector_versions
                SELECT scope, document, version, collection, metadata
                FROM collector_documents WHERE status='published'""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_sync_status (
                scope TEXT PRIMARY KEY, last_success TEXT, last_error TEXT)""")
            # Last processing attempt per document version: pipeline, outcome and evidence.
            db.execute("""CREATE TABLE IF NOT EXISTS collector_attempts (
                scope TEXT, document TEXT, version TEXT, pipeline TEXT NOT NULL,
                status TEXT NOT NULL, detail TEXT, seconds REAL, at TEXT NOT NULL,
                PRIMARY KEY(scope, document))""")
            # Failed processing attempts, committed outside the batch that rolled back.
            db.execute("""CREATE TABLE IF NOT EXISTS collector_failures (
                scope TEXT, document TEXT, version TEXT, count INTEGER NOT NULL,
                last_error TEXT, at TEXT NOT NULL, PRIMARY KEY(scope, document))""")
            # Versions waiting for Collector's extraction, since when (epoch seconds).
            db.execute("""CREATE TABLE IF NOT EXISTS collector_waits (
                scope TEXT, document TEXT, version TEXT NOT NULL, since REAL NOT NULL,
                PRIMARY KEY(scope, document))""")

    def note_failure(self, exc):
        """Count a failed attempt for the document in progress; service outages do not count."""
        if self.current is None:
            return None
        ident, version = self.current
        self.current = None
        outage = (isinstance(exc, httpx.TransportError)
                  or isinstance(exc, httpx.HTTPStatusError)
                  and (exc.response.status_code >= 500 or exc.response.status_code == 429)
                  or not self.healthy())
        if outage:
            return None
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
        with self.catalog.connect() as db:
            row = db.execute("""SELECT version,count FROM collector_failures
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
            count = row[1] + 1 if row and row[0] == version else 1
            db.execute("INSERT OR REPLACE INTO collector_failures VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)",
                       (self.scope, ident, version, count, error))
        self.progress("document_failed", document=ident, attempt=count, error=error)
        return count

    @contextmanager
    def reading(self):
        """Read-only catalog access. Readers never take the write lock that the worker
        holds for a whole batch, so status and search stay available during an import."""
        import sqlite3

        if not self.catalog.database.exists() or not self._has_tables():
            self.initialize()
        db = sqlite3.connect(f"file:{self.catalog.database.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout = 30000")
            yield db
        finally:
            db.close()

    def _has_tables(self):
        import sqlite3

        with sqlite3.connect(f"file:{self.catalog.database.as_posix()}?mode=ro", uri=True, timeout=30) as db:
            names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {"collector_checkpoint", "collector_documents", "collector_sync_status"} <= names

    def status(self):
        with self.reading() as db:
            cursor = db.execute("SELECT cursor FROM collector_checkpoint WHERE scope=?",
                                (self.scope,)).fetchone()
            run = db.execute("SELECT last_success,last_error FROM collector_sync_status WHERE scope=?",
                             (self.scope,)).fetchone()
            counts = dict(db.execute("""SELECT status,COUNT(*) FROM collector_documents
                WHERE scope=? GROUP BY status""", (self.scope,)))
            reconcile = (db.execute("""SELECT offset,total,completed,updated_at
                FROM collector_reconcile_state WHERE scope=?""", (self.scope,)).fetchone()
                if db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                    AND name='collector_reconcile_state'""").fetchone() else None)
            waiting = (db.execute("SELECT COUNT(*), MIN(since) FROM collector_waits WHERE scope=?",
                                  (self.scope,)).fetchone()
                       if db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                           AND name='collector_waits'""").fetchone() else (0, None))
        return {"cursor": cursor[0] if cursor else None, "documents_by_status": counts,
                "awaiting_extraction": {"versions": waiting[0], "oldest_since": waiting[1]},
                "last_success": run[0] if run else None, "last_error": run[1] if run else None,
                "reconcile": ({"offset": reconcile[0], "total": reconcile[1],
                               "completed": bool(reconcile[2]), "updated_at": reconcile[3]}
                              if reconcile else None),
                "activity": self.current_activity()}

    def current_activity(self):
        try:
            return json.loads((self.catalog.database.parent / "sync_progress.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def sync_once(self):
        self.initialize()
        try:
            return self.sync()
        except (httpx.HTTPError, RuntimeError, ValueError, OSError) as exc:
            detail = (f"HTTP_{exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError)
                      else type(exc).__name__)
            with self.catalog.connect() as db:
                db.execute("""INSERT INTO collector_sync_status(scope,last_error) VALUES (?,?)
                    ON CONFLICT(scope) DO UPDATE SET last_error=excluded.last_error""",
                           (self.scope, detail))
            raise

    def get(self, path, **params):
        for attempt in range(4):
            try:
                response = self.http.get(self.collector + path, params=params)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in {429, 502, 503, 504} or attempt == 3:
                    raise
                retry_after = exc.response.headers.get("Retry-After")
                if retry_after:
                    if not retry_after.isdecimal() or int(retry_after) > 30:
                        raise
                    time.sleep(max(2 ** attempt, int(retry_after)))
                    continue
            except httpx.TransportError:
                if attempt == 3:
                    raise
            time.sleep(2 ** attempt)

    def inventory(self):
        """Store a metadata-only snapshot, separate from RAG publication."""
        self.initialize()
        with self.catalog.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_inventory (
                scope TEXT, document TEXT, metadata TEXT NOT NULL,
                PRIMARY KEY(scope, document))""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_inventory_state (
                scope TEXT PRIMARY KEY, anchor INTEGER NOT NULL, cursor INTEGER NOT NULL,
                total INTEGER NOT NULL, completed_at TEXT NOT NULL)""")
            anchor = self.inventory_changes(0)
            snapshot = {}
            offset = 0
            while True:
                page = self.get("/api/documents", offset=offset, limit=200)
                total, items = page["total"], page["items"]
                if type(total) is not int or total < 0 or not isinstance(items, list) or len(items) > 200:
                    raise RuntimeError("invalid_document_page")
                for meta in items:
                    ident = meta["id"]
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
                        raise RuntimeError("invalid_document_id")
                    snapshot[ident] = meta
                offset += len(items)
                if offset >= total:
                    break
                if not items:
                    raise RuntimeError("incomplete_document_inventory")
            cursor = self.inventory_changes(anchor, snapshot)
            final_total = self.get("/api/documents", offset=0, limit=1)["total"]
            if len(snapshot) != final_total:
                raise RuntimeError("inventory_changed_during_pagination")
            db.execute("DELETE FROM collector_inventory WHERE scope=?", (self.scope,))
            db.executemany("INSERT INTO collector_inventory VALUES (?,?,?)",
                           [(self.scope, ident, json.dumps(meta)) for ident, meta in snapshot.items()])
            db.execute("INSERT OR REPLACE INTO collector_inventory_state VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
                       (self.scope, anchor, cursor, final_total))
        return {"available": final_total, "inventoried": len(snapshot), "anchor": anchor, "cursor": cursor}

    def inventory_changes(self, cursor, snapshot=None):
        while True:
            page = self.get("/api/changes", cursor=cursor, limit=200)
            for event in page["items"]:
                ident = event["document_id"]
                if (type(event["cursor"]) is not int or event["cursor"] <= cursor
                        or not re.fullmatch(r"[A-Za-z0-9_-]+", ident)):
                    raise RuntimeError("invalid_inventory_event")
                cursor = event["cursor"]
                if snapshot is not None:
                    try:
                        meta = self.get("/api/documents/" + ident)
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code not in {404, 410}:
                            raise
                        snapshot.pop(ident, None)
                    else:
                        if meta["id"] != ident:
                            raise RuntimeError("document_identity_mismatch")
                        snapshot[ident] = meta
            if type(page["next_cursor"]) is not int or cursor != page["next_cursor"]:
                raise RuntimeError("invalid_next_cursor")
            if not page["items"]:
                return cursor

    def rule(self, metadata):
        provider = self.config.get("provider", {})
        scope = self.config.get("scope", {})
        url = urlsplit(metadata.get("url") or "")
        return (provider.get("id") == "collector-pro"
                and provider.get("trusted") is True
                and (not scope.get("source_ids") or metadata.get("source_id") in scope["source_ids"])
                and (not scope.get("domains") or (url.hostname or "").lower() in scope["domains"])
                and metadata.get("kind") in scope.get("kinds", ["pdf", "txt", "html", "json", "csv", "xlsx"])
                and metadata.get("extraction_status") not in scope.get(
                    "excluded_extraction_statuses", ["failed", "empty", "unsupported"])
                and type(metadata.get("size")) is int
                and 0 < metadata["size"] <= scope.get("max_bytes", 20 * 1024 * 1024)
                and re.fullmatch("[0-9a-f]{64}", metadata.get("sha256") or ""))

    def download(self, meta, path):
        """The original file, verified against Collector's size and SHA-256."""
        self.progress("download_start", document=meta["id"], bytes=meta["size"])
        with self.http.stream("GET", self.collector + path + "/file",
                              params={"version_id": meta["version_id"]}) as response:
            response.raise_for_status()
            raw = bytearray()
            deadline = time.monotonic() + DOWNLOAD_TIMEOUT
            for block in response.iter_bytes(65536):
                raw.extend(block)
                if len(raw) > meta["size"]:
                    raise Quarantine("size_mismatch")
                if time.monotonic() > deadline:
                    raise RuntimeError("download_timeout")
        if len(raw) != meta["size"] or digest(raw) != meta["sha256"]:
            raise Quarantine("original_integrity")
        self.progress("download_complete", document=meta["id"], bytes=len(raw))
        return bytes(raw)

    def collector_text(self, meta, path):
        """Collector's text payload for this version when it is complete and coherent, else
        None (the caller then falls back to local extraction, with the reason recorded)."""
        expected = meta.get("extracted_text_sha256")
        with self.http.stream("GET", self.collector + path + "/text",
                              params={"version_id": meta["version_id"]}) as response:
            if response.status_code in {404, 409, 410}:
                return None, f"text_http_{response.status_code}"
            response.raise_for_status()
            payload = bytearray()
            deadline = time.monotonic() + DOWNLOAD_TIMEOUT
            for block in response.iter_bytes(65536):
                payload.extend(block)
                if len(payload) > MAX_TEXT_BYTES:
                    return None, "text_too_large"
                if time.monotonic() > deadline:
                    raise RuntimeError("text_download_timeout")
        if expected and digest(payload) != expected:
            return None, "text_digest_mismatch"
        try:
            data = json.loads(payload)
            pages = data["pages"]
            if (data["document_id"] != meta["id"] or data["version_id"] != meta["version_id"]
                    or data["status"] not in COLLECTOR_TEXT or not isinstance(pages, list) or not pages
                    or data["text"] != "\n\n".join(page["text"] for page in pages)):
                return None, "text_contract"
            numbers = [page.get("page") for page in pages]
            declared = (data.get("metadata") or {}).get("pages")
            if meta["kind"] == "pdf":
                if numbers != list(range(1, len(pages) + 1)):
                    return None, "text_page_numbers"
                if declared is not None and declared != len(pages):
                    return None, "text_page_count"
            elif any(number is not None for number in numbers) and numbers != list(range(1, len(pages) + 1)):
                return None, "text_page_numbers"
        except (KeyError, TypeError, AttributeError, ValueError):
            return None, "text_contract"
        result = []
        for page in pages:
            row = {"text": clean_text(page["text"]), "extraction_method": "collector"}
            if page.get("page") is not None:
                row["page"] = page["page"]
            if page.get("ocr_reason") and data["status"] == "needs_ocr":
                row["unread"] = True
            result.append(row)
        if all(not row["text"].strip() for row in result) and not any(row.get("unread") for row in result):
            return None, "text_empty"
        return {"pages": result, "page_count_declared": declared is not None}, None

    def stage(self, meta, path, fallback=None):
        """Pages of a version: Collector's text first; the original is downloaded only when it
        is needed (unstated PDF page count, unread pages, or local fallback)."""
        started = time.perf_counter()
        raw, reason, pages, source = None, fallback, None, "collector"
        try:
            if reason is None:
                if meta.get("extraction_status") in COLLECTOR_TEXT:
                    text, reason = self.collector_text(meta, path)
                else:
                    text, reason = None, "collector_status:" + str(meta.get("extraction_status"))
                if text is not None:
                    pages = text["pages"]
                    if meta["kind"] == "pdf" and not text["page_count_declared"]:
                        raw = self.download(meta, path)
                        import pymupdf

                        with pymupdf.open(stream=raw, filetype="pdf") as pdf:
                            if len(pdf) != len(pages):
                                pages, reason = None, "text_page_count"
                if pages is not None:
                    gaps = {page["page"] for page in pages
                            if "page" in page and (page.pop("unread", False) or not page["text"].strip())}
                    if meta["kind"] == "pdf" and gaps:
                        raw = raw or self.download(meta, path)
                        local = {page["page"]: page for page in self.local_extract("pdf", raw, gaps)}
                        pages = [local[page["page"]] if page.get("page") in local
                                 and (local[page["page"]]["text"].strip() or not page["text"].strip()) else page
                                 for page in pages]
                        require_text_pages(pages)
                        source = "collector+local"
                    elif meta["kind"] != "pdf":
                        pages = [page for page in pages if page["text"].strip()]
                    for page in pages:
                        page.pop("unread", None)
            if pages is None:
                raw = raw or self.download(meta, path)
                pages = self.local_extract(meta["kind"], raw)
                source = "local"
                for page in pages:
                    page["text"] = clean_text(page["text"])
            if raw is None:
                self.progress("collector_text_only", document=meta["id"])
        except (Quarantine, httpx.HTTPError):
            raise  # a network failure is retried, never blamed on the document
        except subprocess.TimeoutExpired as exc:
            # A page that local OCR cannot read in time isolates this document only.
            raise Quarantine("ocr_timeout", {"timeout": exc.timeout}) from exc
        except Exception as exc:
            # Extraction is local and deterministic: a malformed original or an OCR engine
            # failure isolates the document instead of stopping the whole batch.
            from app.ingestion.ocr import OCRUnavailable

            reason = "ocr_failed" if isinstance(exc, OCRUnavailable) else "extraction_failed"
            raise Quarantine(reason, {"error": type(exc).__name__, "message": str(exc)[:200]}) from exc
        records = [(page, part) for page in pages for part in split_page(page["text"])]
        methods = {}
        for page in pages:
            methods[page["extraction_method"]] = methods.get(page["extraction_method"], 0) + 1
        self.last_stage = {"pages": len(pages), "chunks": len(records), "methods": methods,
                           "blank_pages": sum(not page["text"].strip() for page in pages),
                           "source": source, "downloaded": raw is not None,
                           "fallback_reason": reason if source == "local" else None,
                           "extract_seconds": round(time.perf_counter() - started, 2)}
        self.progress("clean_complete", document=meta["id"], pages=len(pages), chunks=len(records),
                      methods=methods, seconds=self.last_stage["extract_seconds"])
        if not records or sum(len(part.strip()) for _, part in records) < 40:
            raise Quarantine("insufficient_text", {"chunks": len(records)})
        # Identical content shares one immutable content key; document/version
        # provenance remains in SQLite and in search results.
        name = "cp-" + digest(json.dumps([self.scope, meta["sha256"], MODEL, "3", pages]).encode())[:48]
        corpus = self.corpus()
        started = time.perf_counter()
        # Keep requests below the bounded HTTP timeout; completed sub-batches are
        # content-addressed and reused after interruption.
        for start in range(0, len(records), EMBED_BATCH):
            batch = records[start:start + EMBED_BATCH]
            ids = [f"{name}:{start+i}-{digest(part.encode())}" for i, (_, part) in enumerate(batch)]
            self.progress("chroma_lookup", document=meta["id"], start=start, size=len(batch))
            existing = set(corpus.get(ids=ids, include=[])["ids"])
            missing = [(key, page, part) for key, (page, part) in zip(ids, batch) if key not in existing]
            if missing:
                texts = [part for _, _, part in missing]
                if self.priority:
                    self.priority.wait()
                self.progress("embedding_start", document=meta["id"], start=start, size=len(texts))
                embeddings = self.embed(texts)  # outside the lock: readers wait only for the write
                with self.lock():
                    corpus.upsert(ids=[key for key, _, _ in missing], documents=texts,
                                  embeddings=embeddings, metadatas=[
                        {"content": name, "chunk_sha256": digest(part.encode()),
                         "method": page["extraction_method"],
                         **({"page": page["page"]} if "page" in page else {})}
                        for _, page, part in missing
                    ])
                self.progress("embedding_complete", document=meta["id"], start=start, size=len(texts))
        if self.content_size(name) != len(records):
            raise RuntimeError("staging_count_mismatch")
        self.last_stage["embed_seconds"] = round(time.perf_counter() - started, 2)
        return name

    def local_extract(self, kind, raw, only_pages=None):
        """Local native/OCR extraction; isolated in a child process with a global deadline."""
        if not self.isolate:
            if only_pages is not None:
                return pdf_pages(raw, self.ocr_cache, self.ocr_workers, only_pages)
            return extract(kind, raw, self.ocr_cache, self.ocr_workers)
        from app.ingestion.extract_job import ExtractionIsolated, run_isolated

        try:
            return run_isolated(kind, raw, ocr_cache=self.ocr_cache, workers=self.ocr_workers,
                                only_pages=only_pages, timeout=EXTRACT_TIMEOUT)
        except ExtractionIsolated as exc:
            raise Quarantine(*exc.args) from None

    def corpus(self):
        if self._corpus is None:
            self._corpus = self.vectors.get_or_create_collection(
                CORPUS, configuration={"hnsw": {"space": "cosine"}})
        return self._corpus

    def content_size(self, name):
        return len(self.corpus().get(where={"content": name}, include=[])["ids"])

    def unchanged(self, db, ident, meta, version):
        """A document version already published (with its vectors present) or already
        isolated for a deterministic reason by the current pipeline needs no new work."""
        row = db.execute("""SELECT version,status,collection,metadata FROM collector_documents
            WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
        if not row or row[0] != version or json.loads(row[3]).get("sha256") != meta.get("sha256"):
            return None
        if row[1] == "published" and row[2] and self.content_size(row[2]):
            if json.loads(row[3]).get("extraction_status") == "ocr_review":
                attempt = db.execute("""SELECT pipeline FROM collector_attempts
                    WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
                if not attempt or attempt[0] not in OCR_TEXT_PIPELINES | {PIPELINE}:
                    return None  # indexed before Collector's OCR text was accepted
            return row[1], row[2]
        if row[1].startswith("quarantined:") and row[1].split(":", 1)[1] in DETERMINISTIC:
            attempt = db.execute("""SELECT pipeline,version FROM collector_attempts
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
            if attempt and tuple(attempt) == (PIPELINE, version):
                return row[1], None
        return None

    def process(self, db, ident, refresh=False):
        path = "/api/documents/" + ident
        meta, version, collection = {"id": ident}, None, None
        started, detail, skipped = time.perf_counter(), None, None
        self.last_stage = None
        try:
            self.progress("metadata_start", document=ident)
            meta = self.get(path)
            self.progress("metadata_complete", document=ident, kind=meta.get("kind"))
            if meta["id"] != ident:
                raise RuntimeError("document_identity_mismatch")
            version = meta["version_id"]
            pin = db.execute("""SELECT upstream_version, restored_version FROM collector_restorations
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
            if pin and pin[0] == version:
                saved = db.execute("""SELECT metadata FROM collector_versions
                    WHERE scope=? AND document=? AND version=?""",
                                   (self.scope, ident, pin[1])).fetchone()
                if saved:
                    restored = json.loads(saved[0])
                    if self.rule(restored) and all(meta.get(key) == restored[key] for key in ("source_id", "url")):
                        meta = restored
            else:
                db.execute("DELETE FROM collector_restorations WHERE scope=? AND document=?",
                           (self.scope, ident))
            upstream_version, version = version, meta["version_id"]
            old = db.execute("""SELECT metadata FROM collector_versions
                WHERE scope=? AND document=? AND version=?""", (self.scope, ident, version)).fetchone()
            if old and json.loads(old[0])["sha256"] != meta["sha256"]:
                raise RuntimeError("version_digest_changed")
            status = "withdrawn"
            if self.rule(meta) and version and not refresh:
                skipped = self.unchanged(db, ident, meta, version)
            if skipped:
                status, collection = skipped
            elif self.rule(meta) and version:
                failed = db.execute("""SELECT count,last_error FROM collector_failures
                    WHERE scope=? AND document=? AND version=?""", (self.scope, ident, version)).fetchone()
                if failed and failed[0] >= MAX_ATTEMPTS:
                    raise Quarantine("processing_failed", {"attempts": failed[0], "last_error": failed[1]})
                waiting = self.awaiting(db, ident, version, meta)
                if waiting == "wait":
                    self.progress("awaiting_extraction", document=ident,
                                  collector_status=meta.get("extraction_status"))
                    previous = db.execute("""SELECT status FROM collector_documents
                        WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
                    if previous and previous[0] == "published":
                        return  # the published version stays searchable until the new one is extracted
                    status = "awaiting_extraction"
                else:
                    self.current = (ident, version)
                    collection = self.stage(meta, path, fallback=waiting)
                    latest = self.get(path)
                    if (latest["version_id"] != upstream_version
                            or any(latest.get(key) != meta.get(key) for key in ("id", "source_id", "url"))
                            or version == upstream_version and latest["sha256"] != meta["sha256"]):
                        raise RuntimeError("version_changed_during_indexing")
                    status = "published"
                    db.execute("INSERT OR REPLACE INTO collector_versions VALUES (?,?,?,?,?)",
                               (self.scope, ident, version, collection, json.dumps(meta)))
                    db.execute("DELETE FROM collector_failures WHERE scope=? AND document=?",
                               (self.scope, ident))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in {404, 410}:
                raise
            status = "withdrawn" if version is None else "original_missing"
            if version is None:
                db.execute("DELETE FROM collector_restorations WHERE scope=? AND document=?",
                           (self.scope, ident))
        except Quarantine as exc:
            status = "quarantined:" + exc.args[0]
            detail = exc.args[1] if len(exc.args) > 1 else None
        self.current = None
        db.execute("INSERT OR REPLACE INTO collector_documents VALUES (?,?,?,?,?,?)",
                   (self.scope, ident, version, status, collection, json.dumps(meta)))
        if status != "awaiting_extraction":
            db.execute("DELETE FROM collector_waits WHERE scope=? AND document=?", (self.scope, ident))
        if not skipped and status not in {"withdrawn", "awaiting_extraction"}:
            evidence = {**(self.last_stage or {}), **({"quarantine": detail} if detail else {})}
            db.execute("""INSERT OR REPLACE INTO collector_attempts
                VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                       (self.scope, ident, version, PIPELINE, status, json.dumps(evidence),
                        round(time.perf_counter() - started, 2)))
        self.progress("document_staged", document=ident, status=status, skipped=bool(skipped))

    def awaiting(self, db, ident, version, meta):
        """None when Collector's extraction of this version is settled; "wait" while it is
        pending or processing (first seen now, or within EXTRACTION_WAIT); the fallback reason
        "extraction_wait_expired" once the wait exceeds it."""
        if meta.get("extraction_status") not in AWAITING:
            return None
        row = db.execute("SELECT version, since FROM collector_waits WHERE scope=? AND document=?",
                         (self.scope, ident)).fetchone()
        if not row or row[0] != version:
            db.execute("INSERT OR REPLACE INTO collector_waits VALUES (?,?,?,?)",
                       (self.scope, ident, version, time.time()))
            return "wait"
        return "wait" if time.time() - row[1] < EXTRACTION_WAIT else "extraction_wait_expired"

    def restore(self, ident, version):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
            raise ValueError("invalid_document_id")
        self.initialize()
        with self.catalog.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT metadata FROM collector_versions
                WHERE scope=? AND document=? AND version=?""", (self.scope, ident, version)).fetchone()
            current = db.execute("""SELECT status FROM collector_documents
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
            if not row or not current or current[0] != "published":
                raise ValueError("restoration_requires_active_document")
            meta = json.loads(row[0])
            path = "/api/documents/" + ident
            live = self.get(path)
            if not self.rule(meta) or any(live.get(key) != meta[key] for key in ("id", "source_id", "url")):
                raise ValueError("restoration_not_authorized")
            collection = self.stage(meta, path)
            if self.get(path) != live:
                raise RuntimeError("document_changed_during_restoration")
            db.execute("INSERT OR REPLACE INTO collector_documents VALUES (?,?,?,?,?,?)",
                       (self.scope, ident, version, "published", collection, row[0]))
            db.execute("INSERT OR REPLACE INTO collector_restorations VALUES (?,?,?,?)",
                       (self.scope, ident, live["version_id"], version))

    def sync(self):
        self.initialize()
        self.bootstrap_inventory()
        while True:
            with self.catalog.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT cursor FROM collector_checkpoint WHERE scope=?",
                                 (self.scope,)).fetchone()
                cursor = row[0] if row else 0
                page = self.get("/api/changes", cursor=cursor, limit=20)
                for event in page["items"]:
                    ident = event["document_id"]
                    if type(event["cursor"]) is not int or event["cursor"] <= cursor:
                        raise RuntimeError("invalid_change_cursor")
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
                        raise RuntimeError("invalid_document_id")
                    self.process(db, ident)
                    cursor = event["cursor"]
                if cursor != page["next_cursor"]:
                    raise RuntimeError("invalid_next_cursor")
                db.execute("INSERT OR REPLACE INTO collector_checkpoint VALUES (?,?)",
                           (self.scope, cursor))
                if not page["items"]:
                    db.execute("""INSERT OR REPLACE INTO collector_sync_status
                        VALUES (?,CURRENT_TIMESTAMP,NULL)""", (self.scope,))
                    return cursor

    def bootstrap_inventory(self):
        """Advance to a coherent inventory snapshot instead of replaying its full history."""
        with self.catalog.connect() as db:
            if not db.execute("""SELECT 1 FROM sqlite_master
                    WHERE type='table' AND name='collector_inventory_state'""").fetchone():
                return
            state = db.execute("""SELECT anchor,cursor,total FROM collector_inventory_state
                WHERE scope=?""", (self.scope,)).fetchone()
            checkpoint = db.execute("SELECT cursor FROM collector_checkpoint WHERE scope=?",
                                    (self.scope,)).fetchone()
            current = checkpoint[0] if checkpoint else 0
            if not state or state[0] != state[1] or state[1] <= current:
                return
            rows = db.execute("""SELECT document,metadata FROM collector_inventory
                WHERE scope=?""", (self.scope,)).fetchall()
            if len(rows) != state[2]:
                raise RuntimeError("incomplete_inventory_bootstrap")
            db.execute("BEGIN IMMEDIATE")
            for ident, payload in rows:
                meta = json.loads(payload)
                if self.rule(meta):
                    self.process(db, ident)
                else:
                    db.execute("INSERT OR REPLACE INTO collector_documents VALUES (?,?,?,?,?,?)",
                               (self.scope, ident, meta.get("version_id"), "withdrawn", None, payload))
            db.execute("INSERT OR REPLACE INTO collector_checkpoint VALUES (?,?)",
                       (self.scope, state[1]))

    def reconcile(self, batch_size=10, force=False):
        self.initialize()
        with self.catalog.connect() as db:
            has_inventory = db.execute("""SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='collector_inventory'""").fetchone()
            inventory = (db.execute("""SELECT document,metadata FROM collector_inventory
                WHERE scope=? ORDER BY document""", (self.scope,)).fetchall() if has_inventory else [])
            if not inventory:
                inventory = [(row[0], None) for row in db.execute(
                    "SELECT document FROM collector_documents WHERE scope=? ORDER BY document",
                    (self.scope,)).fetchall()]
            # Financial and banking reports first; stable, so the saved offset stays valid.
            inventory.sort(key=lambda row: priority(json.loads(row[1]) if row[1] else None))
            state = db.execute("""SELECT cursor,total FROM collector_inventory_state
                WHERE scope=?""", (self.scope,)).fetchone() if has_inventory else None
            signature = digest(json.dumps([self.config, list(state) if state else None, len(inventory),
                                           PIPELINE], sort_keys=True).encode())
            db.execute("""CREATE TABLE IF NOT EXISTS collector_reconcile_state (
                scope TEXT PRIMARY KEY, signature TEXT NOT NULL, offset INTEGER NOT NULL,
                total INTEGER NOT NULL, completed INTEGER NOT NULL, updated_at TEXT NOT NULL)""")
            saved = db.execute("""SELECT signature,offset,total,completed
                FROM collector_reconcile_state WHERE scope=?""", (self.scope,)).fetchone()
            if saved and saved[0] == signature and saved[3] and not force:
                transient = [row[0] for row in db.execute("""SELECT document,status FROM collector_documents
                    WHERE scope=? AND (status='original_missing' OR status LIKE 'quarantined:%')
                    ORDER BY document""", (self.scope,)).fetchall()
                    if row[1] == "original_missing" or row[1].split(":", 1)[1] not in DETERMINISTIC]
                # Versions Collector has been extracting for longer than the wait budget.
                transient += [row[0] for row in db.execute("""SELECT document FROM collector_waits
                    WHERE scope=? AND since<? ORDER BY document""", (self.scope, time.time() - EXTRACTION_WAIT))]
                if not transient:
                    return {"processed": 0, "offset": saved[1], "total": saved[2], "completed": True}
            else:
                transient = None
            offset = saved[1] if saved and saved[0] == signature and not force else 0
        if transient:
            with self.catalog.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                for ident in transient:
                    self.process(db, ident)
            return {"processed": 0, "retried": len(transient), "offset": offset,
                    "total": len(inventory), "completed": True}
        while offset < len(inventory):
            batch = inventory[offset:offset + batch_size]
            with self.catalog.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                for ident, payload in batch:
                    meta = json.loads(payload) if payload else None
                    if meta is None or self.rule(meta):
                        self.process(db, ident, refresh=force)
                    else:
                        db.execute("INSERT OR REPLACE INTO collector_documents VALUES (?,?,?,?,?,?)",
                                   (self.scope, ident, meta.get("version_id"), "withdrawn", None, payload))
                offset += len(batch)
                db.execute("""INSERT OR REPLACE INTO collector_reconcile_state
                    VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)""",
                           (self.scope, signature, offset, len(inventory), 0))
                self.progress("batch_committed", offset=offset, total=len(inventory))
        with self.catalog.connect() as db:
            db.execute("""UPDATE collector_reconcile_state SET completed=1,
                updated_at=CURRENT_TIMESTAMP WHERE scope=?""", (self.scope,))
        return {"processed": len(inventory), "offset": offset,
                "total": len(inventory), "completed": True}

    def reconcile_document(self, ident):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
            raise ValueError("invalid_document_id")
        self.initialize()
        with self.catalog.connect() as db:
            row = db.execute("""SELECT metadata FROM collector_inventory
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()
            if not row:
                raise ValueError("document_not_in_inventory")
            if not self.rule(json.loads(row[0])):
                raise ValueError("document_outside_technical_scope")
            db.execute("BEGIN IMMEDIATE")
            self.process(db, ident, refresh=True)
            status = db.execute("""SELECT status FROM collector_documents
                WHERE scope=? AND document=?""", (self.scope, ident)).fetchone()[0]
        return {"document": ident, "status": status}

    def search(self, question, limit=5):
        """One filtered query over the corpus, restricted to currently published content."""
        from chromadb.errors import NotFoundError

        with self.reading() as db:
            rows = db.execute("""SELECT collection, metadata FROM collector_documents
                WHERE scope=? AND status='published'""", (self.scope,)).fetchall()
        published = {}
        for name, payload in rows:
            meta = json.loads(payload)
            if self.rule(meta):
                published.setdefault(name, meta)
        if not published:
            return []
        query = self.embed([question])
        with self.lock():
            vectors = self.reopen() if self.reopen else self.vectors
            try:
                corpus = vectors.get_collection(CORPUS)
            except NotFoundError:
                return []
            # Identical passages published under several documents count once; widen the
            # query until `limit` distinct passages are found or the candidates run out.
            size = limit * 4
            while True:
                result = corpus.query(query_embeddings=query, n_results=size,
                                      where={"content": {"$in": sorted(published)}})
                hits, seen = [], set()
                for distance, text, chunk in zip(result["distances"][0], result["documents"][0],
                                                 result["metadatas"][0]):
                    if chunk["chunk_sha256"] in seen:
                        continue
                    seen.add(chunk["chunk_sha256"])
                    meta = published[chunk["content"]]
                    hits.append({"distance": distance, "text": text, "source": meta["url"],
                                 "version": meta["version_id"], "sha256": meta["sha256"],
                                 "document": meta["id"], "title": meta.get("title"), **chunk})
                if len(hits) >= limit or len(result["ids"][0]) < size or size >= 400:
                    return hits[:limit]
                size *= 4


FINANCIALS_INTERVAL = int(os.getenv("BOURSAMIND_FINANCIALS_INTERVAL", "3600"))
FINANCIALS_TIMEOUT = int(os.getenv("BOURSAMIND_FINANCIALS_TIMEOUT", "3600"))


def consume_requests(sync, directory):
    """Administrator requests queued by /admin/sync/requests (one JSON file each), processed in
    arrival order and removed once handled; the outcome is reported in the progress journal."""
    directory = Path(directory)
    if not directory.is_dir():
        return 0
    handled = 0
    for path in sorted(directory.glob("*.json")):
        try:
            request = json.loads(path.read_text(encoding="utf-8"))
            ident = request["document"]
            if request.get("action") != "reprocess":
                raise ValueError("unsupported_action")
            outcome = sync.reconcile_document(ident)
            sync.progress("admin_request_done", document=ident, status=outcome["status"])
        except (ValueError, KeyError, TypeError) as exc:
            sync.progress("admin_request_rejected", request=path.name, error=str(exc)[:120])
        path.unlink(missing_ok=True)
        handled += 1
    return handled


def published_signature(sync):
    with sync.reading() as db:
        rows = db.execute("""SELECT document, version, collection FROM collector_documents
            WHERE scope=? AND status='published' ORDER BY document""", (sync.scope,)).fetchall()
    return digest(json.dumps(rows).encode())


def refresh_financials(sync, root, force=False):
    """Rebuild collector_financials.sqlite when the published corpus changed, at most once per
    BOURSAMIND_FINANCIALS_INTERVAL, in a child process (memory and crashes stay isolated). The
    previous store is kept as collector_financials.previous.sqlite; the swap is atomic."""
    root = Path(root)
    marker = root / "financials.signature"
    target = root / "collector_financials.sqlite"
    signature = published_signature(sync)
    try:
        previous = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if not force and (previous.get("signature") == signature
                      or time.time() - previous.get("at", 0) < FINANCIALS_INTERVAL and target.exists()):
        return None
    sync.progress("financials_build_start")
    if target.exists():
        import sqlite3

        with sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True) as source,                 sqlite3.connect(root / "collector_financials.previous.sqlite") as backup:
            source.backup(backup)
    result = subprocess.run([sys.executable, "-m", "app.engine.store", "build", "--root", str(root)],
                            capture_output=True, timeout=FINANCIALS_TIMEOUT,
                            cwd=str(Path(__file__).resolve().parents[2]))
    if result.returncode:
        sync.progress("financials_build_failed", message=result.stderr.decode("utf-8", "replace")[-200:])
        return None
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps({"signature": signature, "at": time.time()}), encoding="utf-8")
    os.replace(temporary, marker)
    sync.progress("financials_build_complete")
    return signature


def stop_on_sigterm():
    """`docker stop` / systemd send SIGTERM: stop like Ctrl+C. The open batch transaction
    rolls back, the isolated extraction child is killed, and the next start resumes from the
    last committed checkpoint."""
    import signal

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)


def keep_awake(active):
    """Ask Windows not to sleep while the worker runs (an import interrupted by sleep loses its
    network connections). Display and lid policies are unaffected."""
    if os.name != "nt":
        return
    import ctypes

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if active else 0))


def service_up(http, base):
    try:
        return http.get(f"{base.rstrip('/')}/api/tags", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["inventory", "sync", "status", "watch", "reconcile", "search",
                                              "answer", "restore"])
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--document")
    parser.add_argument("--version")
    parser.add_argument("--collector", required=True)
    parser.add_argument("--root", type=Path, default=COLLECTOR_ROOT)
    parser.add_argument("--config", type=Path, default=COLLECTOR_CONFIG)
    parser.add_argument("--question")
    args = parser.parse_args()
    root = args.root.resolve()
    if root == STORAGE_ROOT.resolve() or STORAGE_ROOT.resolve().is_relative_to(root) or any(
            root == p.resolve() or root.is_relative_to(p.resolve()) or p.resolve().is_relative_to(root)
            for p in PROTECTED_ROOTS):
        parser.error("Use a separate synchronization directory (never the historical data)")
    url = urlsplit(args.collector)
    if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}
            or not (url.scheme == "https" or url.scheme == "http" and (
                url.hostname in {"127.0.0.1", "::1", "localhost"} or os.getenv("COLLECTOR_INTERNAL_HTTP") == "1"))):
        parser.error("Collector must be an HTTPS origin, a loopback HTTP origin, or an HTTP origin on the "
                     "private network with COLLECTOR_INTERNAL_HTTP=1")
    reading = args.operation in {"search", "answer"}
    if reading and not args.question:
        parser.error("--question is required for search and answer")
    if args.operation == "watch" and (os.getenv("COLLECTOR_SYNC_AUTOMATIC") != "1" or args.interval < 60):
        parser.error("Automatic sync requires COLLECTOR_SYNC_AUTOMATIC=1 and an interval of at least 60 seconds")
    from app.config import OLLAMA_EMBED_URL as BASE

    offline = reading or args.operation == "status"
    key = "" if offline else os.getenv("COLLECTOR_READER_API_KEY")
    if not offline and not key:
        parser.error("COLLECTOR_READER_API_KEY is missing")
    try:
        import chromadb
    except ImportError:
        if args.operation not in {"inventory", "status", "sync", "reconcile", "watch"}:
            parser.error("ChromaDB is required for vector operations")

        class UnavailableVectors:
            def __getattr__(self, _name):
                raise RuntimeError("ChromaDB is required to publish admissible documents")

        vectors = UnavailableVectors()
    else:
        vectors = open_persistent_client(root / "vectors")
    with httpx.Client(timeout=25, trust_env=False, headers={"X-API-Key": key}) as collector, \
            httpx.Client(timeout=180, trust_env=False) as ollama:
        sync = CollectorSync(IngestionCatalog(root / "ingestion_catalog.sqlite"),
                             vectors,
                             args.collector.rstrip("/"), collector, json.loads(args.config.read_text(encoding="utf-8")),
                             lambda texts: embed_texts(ollama, texts, BASE),
                             ocr_cache=root / "ocr_cache", ocr_workers=OCR_WORKERS,
                             lock=lambda: store_lock(root / "vectors"), isolate=True,
                             healthy=lambda: service_up(ollama, BASE),
                             priority=InteractivePriority(root / "interactive.priority"),
                             reopen=lambda: open_persistent_client(root / "vectors", fresh=True))
        if reading:
            if args.operation == "answer":
                from app.retrieval.corpus import CollectorCorpus

                result = asyncio.run(CollectorCorpus(root, args.collector.rstrip("/")).answer(args.question))
            else:
                result = sync.search(args.question)
            print(json.dumps(result, ensure_ascii=False))
        elif args.operation == "restore":
            if not args.document or not args.version:
                parser.error("--document and --version are required")
            sync.restore(args.document, args.version)
        elif args.operation == "watch":
            stop_on_sigterm()
            keep_awake(True)
            try:
                while True:
                    try:
                        consume_requests(sync, root / "requests")
                        sync.reconcile(args.batch_size)
                        sync.sync_once()
                        refresh_financials(sync, root)
                    except Exception as exc:  # no single failure may stop the worker
                        try:
                            attempt = sync.note_failure(exc)
                            sync.progress("watch_error", error=type(exc).__name__,
                                          message=str(exc)[:200], document_attempt=attempt)
                            with sync.catalog.connect() as db:
                                db.execute("""INSERT INTO collector_sync_status(scope,last_error)
                                    VALUES (?,?) ON CONFLICT(scope) DO UPDATE SET
                                    last_error=excluded.last_error""",
                                           (sync.scope, type(exc).__name__))
                        except Exception as bookkeeping:  # nor may its own bookkeeping
                            sync.progress("watch_error", error=type(exc).__name__,
                                          message=f"{str(exc)[:120]} (not recorded: {type(bookkeeping).__name__})",
                                          document_attempt=None)
                    try:
                        print(json.dumps(sync.status()), flush=True)
                    except Exception:
                        pass
                    time.sleep(args.interval)
            except KeyboardInterrupt:
                return
            finally:
                keep_awake(False)
        elif args.operation == "reconcile":
            if not 1 <= args.batch_size <= 100:
                parser.error("--batch-size must be between 1 and 100")
            print(sync.reconcile_document(args.document) if args.document
                  else sync.reconcile(args.batch_size, args.force))
        elif args.operation == "sync":
            print(sync.sync_once())
        else:
            print(getattr(sync, args.operation)())


if __name__ == "__main__":
    main()
