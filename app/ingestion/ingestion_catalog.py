
"""Persistent ingestion tracking, separate from financial evidence."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

STATES = {
    "registered": {"processing"},
    "processing": {"indexed", "failed", "needs_review"},
    "failed": {"processing"},
    "needs_review": {"processing"},
    "indexed": set(),
}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class IngestionCatalog:
    def __init__(self, database):
        self.database = Path(database)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.database), timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA busy_timeout = 30000")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                try:
                    db.execute("PRAGMA journal_mode = WAL")
                except sqlite3.OperationalError:
                    pass  # another connection is open: switched by a later connection
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)

        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS ingestion_documents (
                    sha256 TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    pages INTEGER NOT NULL,
                    chunks INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error_code TEXT
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS ingestion_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_sha256 TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY (document_sha256)
                        REFERENCES ingestion_documents(sha256)
                )
            """)

    def register(self, sha256, filename, pages):
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or any(c not in "0123456789abcdef" for c in sha256)
            or not isinstance(filename, str)
            or not filename.strip()
            or Path(filename).name != filename
            or type(pages) is not int
            or pages < 1
        ):
            raise ValueError("Invalid document registration")

        now = timestamp()

        with self.connect() as db:
            existing = db.execute(
                "SELECT * FROM ingestion_documents WHERE sha256 = ?",
                (sha256,),
            ).fetchone()

            if existing:
                if existing["filename"] != filename or existing["pages"] != pages:
                    raise ValueError("Document identity conflict")
                return dict(existing)

            db.execute("""
                INSERT INTO ingestion_documents
                (sha256, filename, status, pages, chunks,
                 created_at, updated_at)
                VALUES (?, ?, 'registered', ?, 0, ?, ?)
            """, (sha256, filename, pages, now, now))

            db.execute("""
                INSERT INTO ingestion_events
                (document_sha256, previous_status, new_status, recorded_at)
                VALUES (?, NULL, 'registered', ?)
            """, (sha256, now))

        return self.get(sha256)

    def get(self, sha256):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM ingestion_documents WHERE sha256 = ?",
                (sha256,),
            ).fetchone()

        return dict(row) if row else None

    def transition(self, sha256, status, *, chunks=None, error_code=None):
        if status not in STATES:
            raise ValueError("Unknown ingestion status")

        if chunks is not None and (
            type(chunks) is not int or chunks < 0
        ):
            raise ValueError("Invalid chunk count")

        if error_code is not None and (
            not isinstance(error_code, str)
            or len(error_code) > 120
        ):
            raise ValueError("Invalid error code")

        now = timestamp()

        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM ingestion_documents WHERE sha256 = ?",
                (sha256,),
            ).fetchone()

            if row is None:
                raise ValueError("Document not registered")

            previous = row["status"]

            if status not in STATES[previous]:
                raise ValueError(
                    f"Invalid transition: {previous} -> {status}"
                )

            if status == "indexed" and (chunks is None or chunks < 1):
                raise ValueError("Indexed document requires chunks")

            new_chunks = row["chunks"] if chunks is None else chunks

            db.execute("""
                UPDATE ingestion_documents
                SET status = ?, chunks = ?, updated_at = ?,
                    error_code = ?
                WHERE sha256 = ?
            """, (
                status, new_chunks, now,
                error_code if status == "failed" else None,
                sha256,
            ))

            db.execute("""
                INSERT INTO ingestion_events
                (document_sha256, previous_status, new_status, recorded_at)
                VALUES (?, ?, ?, ?)
            """, (sha256, previous, status, now))

        return self.get(sha256)

    def history(self, sha256):
        with self.connect() as db:
            rows = db.execute("""
                SELECT previous_status, new_status, recorded_at
                FROM ingestion_events
                WHERE document_sha256 = ?
                ORDER BY id
            """, (sha256,)).fetchall()

        return [dict(row) for row in rows]
