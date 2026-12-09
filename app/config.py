"""Central configuration for BoursaMind AI."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"

def configured_path(environment_variable: str, default: Path) -> Path:
    value = os.getenv(environment_variable)
    return Path(value).expanduser().resolve() if value else default.resolve()

FINANCIAL_DB = configured_path(
    "FINANCIAL_DB_PATH",
    STORAGE_ROOT / "databases" / "financial.db",
)

CLIENT_DB = configured_path(
    "BOURSAMIND_CLIENT_DB",
    STORAGE_ROOT / "databases" / "client_api.sqlite",
)

DOCUMENT_DIR = configured_path(
    "RAG_DOCUMENT_DIR",
    STORAGE_ROOT / "documents",
)

RAG_INDEX = configured_path(
    "RAG_INDEX_FILE",
    STORAGE_ROOT / "indexes" / "rag_index.json",
)

LAKE_ROOT = configured_path(
    "BOURSAMIND_LAKE_ROOT",
    STORAGE_ROOT / "lake",
)

VECTOR_ROOT = configured_path(
    "BOURSAMIND_VECTOR_ROOT",
    STORAGE_ROOT / "vectorstore",
)

COLLECTOR_ROOT = configured_path(
    "BOURSAMIND_COLLECTOR_ROOT",
    PROJECT_ROOT / ".sync4-final-20261208",
)
