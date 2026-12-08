"""Append-only evidence records for the local operator workflow."""
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import sqlite3


def append_evidence(path, cells, checks, corroborations):
    records = [(cell.evidence_id, cell.digest,
                "native_cell" if cell.method == "pymupdf_native_v1" else "ocr_cell",
                asdict(cell)) for cell in cells]
    for kind, items in (("reconciliation", checks), ("corroboration", corroborations)):
        for item in items:
            encoded = json.dumps(item, sort_keys=True, default=str)
            records.append((sha256(encoded.encode()).hexdigest(), item["digest"], kind, item))
    timestamp = datetime.now(timezone.utc).isoformat()
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS financial_evidence_events (
            evidence_id TEXT PRIMARY KEY, document_digest TEXT NOT NULL, kind TEXT NOT NULL,
            payload TEXT NOT NULL, recorded_at TEXT NOT NULL
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS financial_evidence_digest
                      ON financial_evidence_events(document_digest)""")
        db.executemany("INSERT OR IGNORE INTO financial_evidence_events VALUES (?, ?, ?, ?, ?)",
                       ((key, digest, kind, json.dumps(payload, default=str), timestamp)
                        for key, digest, kind, payload in records))


def evidence_history(path, digest):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_evidence_events'").fetchone() is None:
            return []
        return [dict(evidence_id=key, kind=kind, payload=json.loads(payload), recorded_at=timestamp)
                for key, kind, payload, timestamp in db.execute(
                    """SELECT evidence_id, kind, payload, recorded_at FROM financial_evidence_events
                       WHERE document_digest=? ORDER BY recorded_at, evidence_id""", (digest,))]
