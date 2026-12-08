
"""Hybrid financial retrieval with explicit trust boundaries."""

from datetime import date
from pathlib import Path

import httpx

from app.vector_store import open_persistent_client
from app.config import FINANCIAL_DB, VECTOR_ROOT

from app.ingestion.collector_sync import MODEL as EMBED_MODEL
from app.rag_backend.ollama_client import BASE

OLLAMA_URL = f"{BASE}/api/embed"
COLLECTION_NAME = "financial_reports"
VECTOR_PATH = VECTOR_ROOT / "financial_reports_qwen3_06b"


def verified_observations(company, period, scope):
    """Return facts admitted by the shared filing policy."""
    from app.config import DOCUMENT_DIR
    from app.rag_backend.financial_authority import configured_corrections
    from app.rag_backend.financial_contract_evidence import admitted_facts
    from app.rag_backend.financial_store import FinancialStore

    return [row.model_dump(mode="json") for row in admitted_facts(
        FinancialStore(FINANCIAL_DB), DOCUMENT_DIR, company=company.upper(),
        period=date.fromisoformat(period), scope=scope, corrections=configured_corrections(),
    )]


def semantic_passages(question, filename, limit=5, *, scope):
    """Retrieve untrusted documentary context, not verified financial facts."""
    if scope not in ("standalone", "consolidated"):
        raise ValueError("Invalid financial scope")

    if not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")

    if not VECTOR_PATH.is_dir():
        raise FileNotFoundError(VECTOR_PATH)

    with httpx.Client(timeout=120, trust_env=False) as http:
        response = http.post(
            OLLAMA_URL,
            json={"model": EMBED_MODEL, "input": question},
        )
        response.raise_for_status()
        embeddings = response.json()["embeddings"]

    if len(embeddings) != 1 or len(embeddings[0]) != 1024:
        raise ValueError("unexpected embedding dimensions")

    client = open_persistent_client(str(VECTOR_PATH))
    collection = client.get_collection(COLLECTION_NAME)

    results = collection.query(
        query_embeddings=embeddings,
        n_results=limit,
        where={"$and": [
            {"file": filename},
            {"financial_scope": scope},
        ]},
        include=["documents", "metadatas", "distances"],
    )

    passages = []

    for text, metadata, distance in zip(
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0],
    ):
        passages.append({
            "document": metadata["file"],
            "page": metadata["page"],
            "chunk": metadata["chunk"],
            "document_sha256": metadata["document_sha256"],
            "distance": float(distance),
            "text": text,
            "trust_level": "documentary_context_only",
            "financial_scope": "unverified",
        })

    return passages


def retrieve(question, company, period, scope, filename):
    facts = [row for row in verified_observations(company, period, scope)
             if row["source"]["filename"] == filename]
    passages = semantic_passages(question, filename, scope=scope)

    return {
        "company": company.upper(),
        "period": period,
        "requested_scope": scope,
        "verified_facts": facts,
        "documentary_context": passages,
        "scope_warning": (
            "Vector passages are not certified for the requested "
            "financial scope and must not be used as verified facts."
        ),
    }
