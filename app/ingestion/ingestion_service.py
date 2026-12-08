
"""Unified entry point for tracked financial document ingestion."""

from pathlib import Path

from app.config import DOCUMENT_DIR, STORAGE_ROOT
from app.ingestion.document_pipeline import inspect_document
from app.ingestion.ingestion_catalog import IngestionCatalog
from app.ingestion.tracked_ingest import ingest_tracked

CATALOG_PATH = STORAGE_ROOT / "databases" / "ingestion_catalog.sqlite"


def ingest_document(path, *, dry_run=True):
    """Admit new PDFs without silently migrating historical documents."""
    path = Path(path).resolve()

    if path.parent != DOCUMENT_DIR.resolve():
        raise ValueError("Document outside authorized directory")

    if not CATALOG_PATH.is_file():
        raise FileNotFoundError("Permanent ingestion catalog missing")

    inspection = inspect_document(path)

    # Historical data has different chunk IDs and must be
    # reconciled by a dedicated migration, never automatically.
    if inspection["duplicate_of"]:
        return {
            "status": "historical_document_skipped",
            "filename": path.name,
            "sha256": inspection["sha256"],
            "duplicate_of": inspection["duplicate_of"],
            "catalog_modified": False,
        }

    catalog = IngestionCatalog(CATALOG_PATH)

    if dry_run and inspection["status"] == "requires_page_review":
        return {
            "status": "needs_review_preview",
            "filename": path.name,
            "sha256": inspection["sha256"],
            "ocr_candidate_pages": inspection["ocr_candidate_pages"],
            "short_text_review_pages": inspection["short_text_review_pages"],
            "catalog_modified": False,
        }

    return ingest_tracked(path, catalog, dry_run=dry_run)
