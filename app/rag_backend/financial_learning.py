"""Local opt-in feedback queue. Training export requires operator approval."""
from contextlib import closing
from datetime import datetime, timezone
import json
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .financial_models import Request

FEEDBACK_FIELDS = ("response_id", "category", "metric")


class Feedback(Request):
    response_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    category: Literal["incorrect_amount", "incorrect_citation", "missing_context", "helpful"]
    metric: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    consent_for_reviewed_export: bool = False


class LearningStore:
    def __init__(self, financial_store):
        self.store = financial_store

    def record_response(self, report):
        with closing(self.store.connect()) as db, db:
            self._event_table(db)
            db.execute("INSERT INTO report_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (report.response_id, report.model_version, report.ai_status, report.document_hash,
                        report.scope, str(report.period), datetime.now(timezone.utc).isoformat()))

    def _event_table(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS report_events (
            id TEXT PRIMARY KEY, model TEXT, status TEXT NOT NULL, digest TEXT NOT NULL,
            scope TEXT NOT NULL, period TEXT NOT NULL, created_at TEXT NOT NULL
        )""")

    def _feedback_table(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS financial_feedback (
            id TEXT PRIMARY KEY, response_id TEXT NOT NULL, category TEXT NOT NULL, metric TEXT,
            consent INTEGER NOT NULL, correction TEXT
        )""")

    def submit(self, feedback):
        with closing(self.store.connect()) as db, db:
            self._event_table(db)
            if not db.execute("SELECT 1 FROM report_events WHERE id=?", (feedback.response_id,)).fetchone():
                return None
            self._feedback_table(db)
            identity = uuid4().hex
            db.execute("INSERT INTO financial_feedback VALUES (?, ?, ?, ?, ?, NULL)",
                       (identity, *(getattr(feedback, field) for field in FEEDBACK_FIELDS),
                        feedback.consent_for_reviewed_export))
            return identity

    def approve_verified_cell(self, feedback_id):
        """Operator-only approval from immutable verified source cells."""
        with closing(self.store.connect()) as db, db:
            self._feedback_table(db)
            row = db.execute("""SELECT f.metric, e.digest, e.scope, e.period FROM financial_feedback f
                JOIN report_events e ON e.id=f.response_id WHERE f.id=? AND f.consent=1
                AND f.correction IS NULL""", (feedback_id,)).fetchone()
            if row is None:
                return False
            metric, digest, scope, period = row
            snapshot = self.store.by_hash(digest)
            if snapshot is not None:
                from .financial_catalog import revise
                snapshot = revise(snapshot)
            for obs in snapshot.observations if snapshot else ():
                if (obs.status == "VERIFIED" and obs.metric == metric and obs.scope == scope and
                        str(obs.period) == period):
                    db.execute("UPDATE financial_feedback SET correction=? WHERE id=?",
                               (obs.model_dump_json(), feedback_id))
                    return True
            return False

    def approved_examples(self):
        with closing(self.store.connect()) as db, db:
            self._feedback_table(db)
            rows = db.execute("""SELECT id, category, correction FROM financial_feedback
                WHERE consent=1 AND correction IS NOT NULL ORDER BY id""").fetchall()
        return [{"feedback_id": key, "category": category, "verified_observation": json.loads(correction)}
                for key, category, correction in rows]


def release_gate(*, unsupported_claims: int, provenance_errors: int, passed: int, total: int):
    return total > 0 and passed == total and unsupported_claims == provenance_errors == 0
