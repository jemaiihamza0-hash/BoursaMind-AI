
"""Track ChromaDB document ingestion with a separate SQLite catalog."""

from pathlib import Path
from contextlib import closing
import sqlite3
import chromadb

from app.ingestion import chroma_ingest
from app.ingestion.document_pipeline import inspect_document
from app.ingestion.ingestion_catalog import IngestionCatalog



def verify_vector_integrity(path, digest):
    """Fail closed unless every expected chunk is persisted."""
    records = chroma_ingest.chunks_from_pdf(path)

    if not records:
        raise RuntimeError("No expected chunks")

    expected = {}

    for record in records:
        record_id = chroma_ingest.chunk_id(record)

        if record_id in expected:
            raise RuntimeError("Duplicate expected chunk ID")

        expected[record_id] = record

    client = chromadb.PersistentClient(
        path=str(chroma_ingest.VECTOR_PATH)
    )
    collection = client.get_collection(chroma_ingest.COLLECTION)

    actual = collection.get(
        where={"document_sha256": digest},
        include=["metadatas", "documents"],
    )

    if set(actual["ids"]) != set(expected):
        raise RuntimeError("Incomplete or unexpected document chunks")

    for index, record_id in enumerate(actual["ids"]):
        record = expected[record_id]
        metadata = actual["metadatas"][index]

        if (
            actual["documents"][index] != record["text"]
            or metadata.get("file") != path.name
            or metadata.get("page") != record["page"]
            or metadata.get("pdf_page_index") != record["pdf_page_index"]
            or metadata.get("chunk") != record["chunk"]
            or metadata.get("document_sha256") != digest
            or metadata.get("embedding_model") != chroma_ingest.MODEL
            or metadata.get("extraction_method") != record["extraction_method"]
            or metadata.get("financial_scope") != record["financial_scope"]
            or metadata.get("scope_certified") is not False
        ):
            raise RuntimeError("Chunk provenance mismatch")

    return len(expected)

class IngestionBusy(RuntimeError):
    pass


def ingest_tracked(path, catalog, *, dry_run=True):
    if not isinstance(catalog, IngestionCatalog):
        raise TypeError("IngestionCatalog required")
    if dry_run:
        return _ingest_tracked(path, catalog, dry_run=True)
    lock_path = chroma_ingest.VECTOR_PATH / "ingestion-lock.sqlite"
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise IngestionBusy("Ingestion already running") from exc
            raise
        return _ingest_tracked(path, catalog, dry_run=False)


def _ingest_tracked(path, catalog, *, dry_run):

    path = Path(path).resolve()

    allowed_root = chroma_ingest.DOCUMENT_DIR.resolve()

    if path.parent != allowed_root:
        raise ValueError(
            "PDF must be inside the configured document directory"
        )

    # Preview must not write to the catalog or vector store.
    if dry_run:
        return chroma_ingest.ingest(path, dry_run=True)

    inspection = inspect_document(path)
    digest = inspection["sha256"]

    catalog.initialize()
    record = catalog.register(
        digest,
        inspection["filename"],
        inspection["page_count"],
    )

    # An indexed record must be reconciled, never silently reprocessed.
    if record["status"] == "indexed":
        preview = chroma_ingest.ingest(path, dry_run=True)
        if preview["status"] not in (
            "already_indexed", "skipped_existing"
        ):
            raise RuntimeError("Indexed catalog/vector mismatch")
        verify_vector_integrity(path, digest)
        return preview

    if record["status"] != "processing":
        catalog.transition(digest, "processing")

    if inspection["status"] == "requires_page_review":
        catalog.transition(digest, "needs_review")
        return {
            "status": "needs_review",
            "filename": path.name,
            "ocr_candidate_pages": inspection["ocr_candidate_pages"],
            "short_text_review_pages": inspection["short_text_review_pages"],
        }

    try:
        result = chroma_ingest.ingest(path, dry_run=False)

        if result["status"] not in (
            "indexed",
            "already_indexed",
            "skipped_existing",
        ):
            raise RuntimeError("Ingestion requires reconciliation")

        # Verify the real vector count before recording success.
        client = chromadb.PersistentClient(
            path=str(chroma_ingest.VECTOR_PATH)
        )
        collection = client.get_collection(chroma_ingest.COLLECTION)

        count = verify_vector_integrity(path, digest)

        catalog.transition(digest, "indexed", chunks=count)
        return {
            **result,
            "catalog_status": "indexed",
            "catalog_chunks": count,
        }

    except Exception as error:
        # Store an error category, not potentially sensitive source text.
        catalog.transition(
            digest,
            "failed",
            error_code=type(error).__name__[:120],
        )
        raise
