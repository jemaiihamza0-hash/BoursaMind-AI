
"""Hybrid analysis: verified financial calculations + separate PDF context."""

import hashlib
import json
from pathlib import Path
import sqlite3

import httpx
from chromadb.errors import ChromaError

from app.config import DOCUMENT_DIR, FINANCIAL_DB, RAG_INDEX
from app.evidence.evidence_guard import ollama_provider
from app.rag.hybrid_retrieval import retrieve
from app.rag.local_client import LocalFinancialClient
from app.rag.rag_integration import financial_analysis
from app.rag_backend import ollama_client


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def analyze(
    question,
    company,
    period,
    scope,
    filename,
    ratios,
    language="fr",
):
    if scope not in ("standalone", "consolidated"):
        raise ValueError("Invalid financial scope")

    if not isinstance(filename, str) or Path(filename).name != filename:
        raise ValueError("Invalid document filename")

    index = json.loads(RAG_INDEX.read_text(encoding="utf-8-sig"))
    expected = index["document_hashes"].get(filename)
    document = DOCUMENT_DIR / filename

    if not document.is_file() or not isinstance(expected, str):
        raise ValueError("Document not registered")

    if sha256(document) != expected.lower():
        raise ValueError("Document integrity failure")

    # SQLite facts and vector passages remain separated.
    context_unavailable = False
    try:
        passages = retrieve(question=question, company=company, period=period, scope=scope,
                            filename=filename)["documentary_context"]
    except (OSError, ChromaError, httpx.HTTPError, sqlite3.Error):
        passages = []
        context_unavailable = True

    complete = ollama_provider(
        model=ollama_client.MODEL,
        base_url=ollama_client.BASE,
        timeout=180,
        max_tokens=4096,
    )
    model_unavailable = False

    def provider(system, payload):
        nonlocal model_unavailable
        try:
            return complete(system, payload)
        except OSError:
            model_unavailable = True
            return json.dumps({"results": json.loads(payload)["verified_values"]})

    # Reuse existing Evidence Guard orchestration.
    financial = financial_analysis(
        question=question,
        client=LocalFinancialClient(FINANCIAL_DB, document_dir=DOCUMENT_DIR, allowed_hashes={expected}),
        provider=provider,
        language=language,
        companies=[company.upper()],
        scope=scope,
        periods=[period],
        ratios=ratios,
        comparable=True,
    )

    # Vector passages are never supplied as verified financial facts.
    context = [
        {
            "document": item["document"],
            "page": item["page"],
            "chunk": item["chunk"],
            "document_sha256": item["document_sha256"],
            "distance": item["distance"],
            "excerpt": item["text"][:350],
            "trust_level": "documentary_context_only",
            "financial_scope": "unverified",
        }
        for item in passages
    ]

    return {
        "company": company.upper(),
        "period": period,
        "scope": scope,
        "financial_analysis": financial,
        "documentary_context": context,
        "context_used_for_verified_calculations": False,
        "document_scope_certified": False,
        "integration_status": "separate_verified_facts_and_untrusted_context",
        **({"documentary_context_status": "unavailable"} if context_unavailable else {}),
        **({"model_status": "deterministic_fallback"} if model_unavailable else {}),
    }
