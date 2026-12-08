"""Local versioned store. Each document is committed as one atomic snapshot."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3

from .financial_models import Extraction
from app.config import FINANCIAL_DB

DB_PATH = FINANCIAL_DB


class FinancialStore:
    def __init__(self, path: Path):
        self.path = path

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS financial_documents (
                        digest TEXT PRIMARY KEY,
                        company TEXT NOT NULL,
                        payload TEXT NOT NULL
                    )
                """)
                connection.execute("CREATE INDEX IF NOT EXISTS financial_company ON financial_documents(company)")
        except BaseException:
            connection.close()
            raise
        return connection

    def save(self, extraction: Extraction) -> tuple[Extraction, bool]:
        with closing(self.connect()) as db, db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO financial_documents(digest, company, payload) VALUES (?, ?, ?)",
                (extraction.document_hash, extraction.company, extraction.model_dump_json()),
            )
            if cursor.rowcount == 1:
                return extraction, False
            row = db.execute("SELECT payload FROM financial_documents WHERE digest = ?",
                             (extraction.document_hash,)).fetchone()
            return Extraction.model_validate_json(row[0]), True

    def by_hash(self, digest: str) -> Extraction | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT payload FROM financial_documents WHERE digest = ?", (digest,)).fetchone()
        return Extraction.model_validate_json(row[0]) if row else None

    def versions(self, company: str) -> list[Extraction]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT payload FROM financial_documents WHERE company = ? ORDER BY digest",
                              (company.upper(),)).fetchall()
        return [Extraction.model_validate_json(row[0]) for row in rows]

    def read_evidence_versions(self, company: str) -> list[Extraction]:
        """Read saved snapshots without initialization, migrations or revisions."""
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute(
                "SELECT digest, payload FROM financial_documents WHERE company = ? ORDER BY digest",
                (company.upper(),),
            ).fetchall()
        snapshots = []
        for digest, payload in rows:
            snapshot = Extraction.model_validate_json(payload)
            if (snapshot.document_hash != digest or snapshot.company.upper() != company.upper()):
                raise ValueError("Financial snapshot identity mismatch")
            snapshots.append(snapshot)
        return snapshots

    def issuers(self) -> tuple[str, ...]:
        with closing(self.connect()) as db:
            return tuple(row[0] for row in db.execute(
                "SELECT DISTINCT company FROM financial_documents ORDER BY company"))

    def select(self, company: str, digest: str | None = None) -> Extraction | None:
        with closing(self.connect()) as db:
            if digest:
                row = db.execute("SELECT payload FROM financial_documents WHERE company = ? AND digest = ?",
                                 (company.upper(), digest)).fetchone()
            else:
                row = db.execute("SELECT payload FROM financial_documents WHERE company = ? ORDER BY rowid DESC LIMIT 1",
                                 (company.upper(),)).fetchone()
        return Extraction.model_validate_json(row[0]) if row else None


    def registration(self, digest: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT digest, company, json_extract(payload, '$.document_id'),
                       json_extract(payload, '$.company_name')
                FROM financial_documents WHERE digest = ?
            """, (digest,)).fetchone()
        if row is None:
            return None
        return dict(zip(("document_hash", "company", "document_id", "company_name"), row))

    def revision(self, snapshot: Extraction, ruleset: str) -> dict:
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS validation_revisions (
                    digest TEXT NOT NULL, ruleset TEXT NOT NULL, created_at TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY (digest, ruleset)
                )
            """)
            db.execute("INSERT OR IGNORE INTO validation_revisions VALUES (?, ?, ?, ?)",
                       (snapshot.document_hash, ruleset, datetime.now(timezone.utc).isoformat(),
                        snapshot.model_dump_json()))
            created_at, payload = db.execute(
                "SELECT created_at, payload FROM validation_revisions WHERE digest = ? AND ruleset = ?",
                (snapshot.document_hash, ruleset),
            ).fetchone()
        return {"ruleset": ruleset, "created_at": created_at,
                "extraction": Extraction.model_validate_json(payload)}
