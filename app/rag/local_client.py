"""Local read-only adapter compatible with financial_analysis."""

import sqlite3
from pathlib import Path

from app.rag.rag_integration import SourceError


class LocalFinancialClient:
    def __init__(self, database, *, document_dir=None, allowed_hashes=None):
        from app.config import DOCUMENT_DIR

        self.database = Path(database).resolve()
        self.document_dir = DOCUMENT_DIR if document_dir is None else Path(document_dir)
        self.allowed_hashes = allowed_hashes
        if not self.database.is_file():
            raise FileNotFoundError(self.database)

    def contract_calculation(self, company, period, scope, metric_id):
        from datetime import date
        from app.rag_backend.financial_authority import configured_corrections
        from app.rag_backend.financial_contract_evidence import select_contract_evidence
        from app.rag_backend.financial_store import FinancialStore

        try:
            result = select_contract_evidence(
                FinancialStore(self.database), self.document_dir, company=company,
                period=date.fromisoformat(period), scope=scope, metric_id=metric_id,
                corrections=configured_corrections(),
            )
        except sqlite3.Error as exc:
            raise SourceError("local_financial_database_unavailable") from exc
        if self.allowed_hashes is not None and any(
                source.document_hash not in self.allowed_hashes for source in result.sources):
            return result.model_copy(update={"status": "unverified_input", "value": None,
                                             "unavailable_reason": "unverified_evidence",
                                             "evidence_status": None, "operands": (), "sources": ()})
        return result

    def observations(self, company, period, scope, statement=None):
        from datetime import date
        from app.rag_backend.financial_authority import configured_corrections
        from app.rag_backend.financial_contract_evidence import admitted_facts
        from app.rag_backend.financial_store import FinancialStore

        try:
            rows = admitted_facts(
                FinancialStore(self.database), self.document_dir, company=company.upper(),
                period=date.fromisoformat(str(period)), scope=scope,
                corrections=configured_corrections(), allowed_hashes=self.allowed_hashes,
            )
            for row in rows:
                if statement is None or row.statement == statement:
                    yield row.model_dump(mode="json")
        except sqlite3.Error as exc:
            raise SourceError("local_financial_database_unavailable") from exc
