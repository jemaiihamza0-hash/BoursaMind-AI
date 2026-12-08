
"""Administrative ingestion reporting API.

Security is injected from the existing Control Center authorization.
No independent authentication mechanism is introduced.
"""

import logging
import os
import re
import sqlite3
from pathlib import Path
from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymupdf import FileDataError

from app.config import DOCUMENT_DIR
from app.ingestion import ingestion_service
from app.ingestion.ingestion_service import CATALOG_PATH
from app.ingestion.tracked_ingest import IngestionBusy

LOGGER = logging.getLogger(__name__)

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def read_catalog(query, parameters=()):
    if not CATALOG_PATH.is_file():
        raise HTTPException(503, "Ingestion catalog unavailable")

    uri = CATALOG_PATH.resolve().as_uri() + "?mode=ro"

    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute(query, parameters).fetchall()
            ]
    except sqlite3.Error:
        raise HTTPException(503, "Ingestion catalog unavailable")



class IngestionRequest(BaseModel):
    filename: str = Field(min_length=5, max_length=255)


def reserved_name(filename):
    # os.path.isreserved replaces PurePath.is_reserved (deprecated in 3.13, removed in 3.15).
    checker = getattr(os.path, "isreserved", None)
    return checker(filename) if checker else Path(filename).is_reserved()


def authorized_document(filename):
    if (
        not isinstance(filename, str)
        or filename in {".", ".."}
        or Path(filename).name != filename
        or "\\\\" in filename
        or "/" in filename
        or not filename.lower().endswith(".pdf")
        or any(ord(c) < 32 or c in ':*?"<>|' for c in filename)
        or filename != filename.strip()
        or reserved_name(filename)
    ):
        raise HTTPException(422, "Invalid PDF filename")

    root = DOCUMENT_DIR.resolve()
    source = root / filename
    if source.is_symlink():
        raise HTTPException(403, "Document path rejected")
    path = source.resolve()

    if path.parent != root:
        raise HTTPException(403, "Document path rejected")

    if not path.is_file():
        raise HTTPException(404, "Document not found")

    return path


def execute_ingestion(filename, *, dry_run):
    try:
        return ingestion_service.ingest_document(authorized_document(filename), dry_run=dry_run)
    except HTTPException:
        raise
    except IngestionBusy:
        raise HTTPException(409, "Ingestion already running") from None
    except (ValueError, FileDataError):
        raise HTTPException(422, "PDF rejected or ingestion validation failed") from None
    except Exception:
        LOGGER.exception("Ingestion failed unexpectedly")
        raise HTTPException(503, "Ingestion unavailable") from None

def create_router(admin_authorization):
    """Require an existing administrator authorization dependency."""

    router = APIRouter(
        prefix="/admin/ingestion",
        tags=["Ingestion Administration"],
        dependencies=[Depends(admin_authorization)],
    )

    @router.get("/documents")
    def documents(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        rows = read_catalog(
            """
            SELECT sha256, filename, status, pages, chunks,
                   created_at, updated_at, error_code
            FROM ingestion_documents
            ORDER BY created_at DESC, sha256
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )

        return {
            "items": rows,
            "offset": offset,
            "limit": limit,
        }

    @router.get("/documents/{sha256}/events")
    def events(sha256: str):
        if not SHA256_PATTERN.fullmatch(sha256):
            raise HTTPException(422, "Invalid SHA256")

        document = read_catalog(
            "SELECT sha256 FROM ingestion_documents WHERE sha256 = ?",
            (sha256,),
        )

        if not document:
            raise HTTPException(404, "Document not found")

        rows = read_catalog(
            """
            SELECT id, previous_status, new_status, recorded_at
            FROM ingestion_events
            WHERE document_sha256 = ?
            ORDER BY id
            LIMIT 1000
            """,
            (sha256,),
        )

        return {"sha256": sha256, "events": rows}

    @router.get("/errors")
    def errors(
        limit: int = Query(default=50, ge=1, le=100),
    ):
        rows = read_catalog(
            """
            SELECT sha256, filename, status, error_code, updated_at
            FROM ingestion_documents
            WHERE status IN ('failed', 'needs_review')
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )

        return {"items": rows}


    @router.post("/preview")
    def preview(body: IngestionRequest):
        return execute_ingestion(body.filename, dry_run=True)

    @router.post("/run")
    def run(body: IngestionRequest):
        return execute_ingestion(body.filename, dry_run=False)

    return router
