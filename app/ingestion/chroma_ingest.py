
"""Safe, resumable indexing for new text-readable PDF documents."""

import hashlib
import math
from pathlib import Path

import chromadb
import httpx
from app.config import DOCUMENT_DIR, VECTOR_ROOT
from app.ingestion.document_pipeline import extract_document_pages, inspect_document

MODEL = "qwen3-embedding:0.6b"
COLLECTION = "financial_reports"
VECTOR_PATH = VECTOR_ROOT / "financial_reports_qwen3_06b"

def embed_texts(http, texts, base="http://127.0.0.1:11434"):
    response = http.post(f"{base.rstrip('/')}/api/embed", json={"model": MODEL, "input": texts})
    response.raise_for_status()
    vectors = response.json()["embeddings"]
    if len(vectors) != len(texts) or any(
        len(vector) != 1024 or not all(math.isfinite(x) for x in vector)
        for vector in vectors
    ):
        raise ValueError("Invalid embedding response")
    return vectors


def chunk_id(record):
    identity = (
        f'{record["document_sha256"]}|{record["page"]}|'
        f'{record["chunk"]}|{record["text"]}'
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def chunks_from_pdf(path, *, ocr_factory=None):
    from app.rag_backend.rag import split_page

    records = []
    path = Path(path).resolve()
    digest, pages, classification = extract_document_pages(path, ocr_factory=ocr_factory)
    for page in pages:
        for chunk_number, text_chunk in enumerate(split_page(page["text"])):
            records.append({
                "document_sha256": digest,
                "file": path.name,
                "page": page["page"],
                "pdf_page_index": page["pdf_page_index"],
                "chunk": chunk_number,
                "text": text_chunk,
                "extraction_method": page["extraction_method"],
                **classification,
            })

    return records


def ingest(path, *, dry_run=True):
    path = Path(path).resolve()
    document_root = DOCUMENT_DIR.resolve()

    if path.parent != document_root:
        raise ValueError("PDF must be inside storage/documents")

    inspection = inspect_document(path)

    if not VECTOR_PATH.is_dir():
        raise FileNotFoundError("Existing vector store not found")

    client = chromadb.PersistentClient(path=str(VECTOR_PATH))
    collection = client.get_collection(COLLECTION)

    before_total = collection.count()

    if inspection["status"] == "already_known":
        if not collection.get(
            where={"document_sha256": inspection["sha256"]},
            limit=1,
        )["ids"]:
            raise ValueError("Known document missing from ChromaDB")

        return {
            "status": "skipped_existing",
            "filename": path.name,
            "added": 0,
            "collection_count": before_total,
        }

    if inspection["status"] != "ready_for_indexing":
        raise ValueError(
            "Document requires manual page review or OCR before indexing"
        )

    digest = inspection["sha256"]

    same_name = collection.get(
        where={"file": path.name},
        include=["metadatas"],
    )

    if any(
        item["document_sha256"] != digest
        for item in same_name["metadatas"]
    ):
        raise ValueError("Filename collision in ChromaDB")

    same_hash = collection.get(
        where={"document_sha256": digest},
        limit=1,
    )

    if same_hash["ids"] and not same_name["ids"]:
        return {
            "status": "skipped_duplicate_content",
            "filename": path.name,
            "added": 0,
            "collection_count": before_total,
        }

    records = chunks_from_pdf(path)

    if not records:
        raise ValueError("No usable text chunks")

    for record in records:
        if record["document_sha256"] != digest:
            raise ValueError("Extraction digest mismatch")
        record["id"] = chunk_id(record)

    if len({r["id"] for r in records}) != len(records):
        raise ValueError("Duplicate chunk identifiers")

    # Existing IDs are checked for safe retries.
    existing = set()

    for start in range(0, len(records), 100):
        batch = records[start:start + 100]
        found = collection.get(
            ids=[r["id"] for r in batch],
            include=["metadatas"],
        )

        for record_id, metadata in zip(
            found["ids"], found["metadatas"]
        ):
            if metadata["document_sha256"] != digest:
                raise ValueError("Chunk ID collision")
            existing.add(record_id)

    missing = [r for r in records if r["id"] not in existing]

    if not missing:
        return {
            "status": "already_indexed",
            "filename": path.name,
            "added": 0,
            "total_chunks": len(records),
            "collection_count": before_total,
        }

    if dry_run:
        return {
            "status": "dry_run",
            "filename": path.name,
            "total_chunks": len(records),
            "already_indexed": len(existing),
            "to_add": len(missing),
            "collection_count": before_total,
        }

    # Revalidate source before writing.
    from app.ingestion.document_pipeline import file_sha256
    if file_sha256(path) != digest:
        raise ValueError("PDF changed during ingestion")

    # Resume by adding only missing chunks.
    with httpx.Client(timeout=180, trust_env=False) as http:
        for start in range(0, len(missing), 8):
            batch = missing[start:start + 8]

            vectors = embed_texts(http, [r["text"] for r in batch])

            if file_sha256(path) != digest:
                raise ValueError("PDF changed during indexing")

            collection.add(
                ids=[r["id"] for r in batch],
                documents=[r["text"] for r in batch],
                embeddings=vectors,
                metadatas=[
                    {
                        "file": r["file"],
                        "page": r["page"],
                        "pdf_page_index": r["pdf_page_index"],
                        "chunk": r["chunk"],
                        "document_sha256": r["document_sha256"],
                        "embedding_model": MODEL,
                        "extraction_method": r["extraction_method"],
                        "financial_scope": r["financial_scope"],
                        "scope_certified": r["scope_certified"],
                        "company": r["company"],
                        "fiscal_year": r["fiscal_year"],
                        "document_type": r["document_type"],
                        "period": r["period"],
                        "currency": r["currency"],
                        "classification_status": r["classification_status"],
                    }
                    for r in batch
                ],
            )

    indexed = collection.get(
        ids=[r["id"] for r in records]
    )["ids"]

    if len(indexed) != len(records):
        raise RuntimeError("Incomplete indexing; rerun to resume")

    return {
        "status": "indexed",
        "filename": path.name,
        "added": len(missing),
        "total_chunks": len(records),
        "collection_count": collection.count(),
    }
