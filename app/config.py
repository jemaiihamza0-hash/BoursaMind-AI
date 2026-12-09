"""Central configuration for BoursaMind AI.

Every setting comes from the environment (an optional `.env` next to the project is loaded
first and never overrides real variables). Paths are absolute after resolution, so the same
code runs from a Windows checkout or a Linux container with persistent volumes."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def setting(environment_variable: str, default: str = "") -> str:
    """The variable's value, or `default` when it is unset or empty (as in a copied .env.example)."""
    value = (os.getenv(environment_variable) or "").strip()
    return value or default


def configured_path(environment_variable: str, default: Path) -> Path:
    value = setting(environment_variable)
    return Path(value).expanduser().resolve() if value else default.resolve()


def configured_int(environment_variable: str, default: int, low: int, high: int) -> int:
    value = int(setting(environment_variable) or default)
    if not low <= value <= high:
        raise ValueError(f"{environment_variable} must be between {low} and {high}")
    return value


def configured_list(environment_variable: str) -> list[str]:
    return [item.strip() for item in setting(environment_variable).split(",") if item.strip()]


# --- Persistent data (volumes) -------------------------------------------------------
STORAGE_ROOT = configured_path("BOURSAMIND_STORAGE_ROOT", PROJECT_ROOT / "storage")
CLIENT_DB = configured_path("BOURSAMIND_CLIENT_DB", STORAGE_ROOT / "databases" / "client_api.sqlite")
# Historical data kept untouched (never written by this code): the synchronization root
# must not overlap them.
PROTECTED_ROOTS = (STORAGE_ROOT / "lake", STORAGE_ROOT / "databases", STORAGE_ROOT / "vectorstore",
                   STORAGE_ROOT / "documents", STORAGE_ROOT / "indexes")
# Collector Pro corpus: catalog, vectors, financial observations, OCR cache, checkpoints.
COLLECTOR_ROOT = configured_path("BOURSAMIND_COLLECTOR_ROOT", STORAGE_ROOT / "corpus")
COLLECTOR_CONFIG = configured_path("BOURSAMIND_COLLECTOR_CONFIG", PROJECT_ROOT / "config" / "collector_sync.json")

# --- Models (all local or self-hosted; no paid AI service) -----------------------------
OLLAMA_BASE_URL = setting("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
# Embeddings may run on another (self-hosted) Ollama than generation.
OLLAMA_EMBED_URL = setting("OLLAMA_EMBED_URL", OLLAMA_BASE_URL).rstrip("/")
# "ollama": the LLM writes the explanation of computed results and excerpts.
# "off": extractive mode, no generation (the deterministic engine still answers).
GENERATION = setting("BOURSAMIND_GENERATION", "ollama").strip().lower()
if GENERATION not in {"ollama", "off"}:
    raise ValueError("BOURSAMIND_GENERATION must be 'ollama' or 'off'")
CHAT_MODEL = setting("OLLAMA_CHAT_MODEL", "qwen3.5:9b-q4_K_M")
CHAT_CONTEXT = configured_int("OLLAMA_CONTEXT", 4096, 1024, 131072)
CHAT_TIMEOUT = float(setting("OLLAMA_TIMEOUT_SECONDS", "180"))
# Concurrent generations sent to the model (one on a CPU-only host).
LLM_CONCURRENCY = configured_int("BOURSAMIND_LLM_CONCURRENCY", 1, 1, 16)

# --- API -------------------------------------------------------------------------------
# Networks allowed to call the API over plain HTTP (private Docker network, loopback).
# Every other client must arrive over HTTPS (X-Forwarded-Proto from a trusted proxy).
INTERNAL_NETWORKS = configured_list("BOURSAMIND_INTERNAL_NETWORKS") or ["127.0.0.0/8", "::1/128"]
# Reverse proxies whose X-Forwarded-For / X-Forwarded-Proto headers are trusted.
TRUSTED_PROXIES = configured_list("BOURSAMIND_TRUSTED_PROXIES")
# Browser origins allowed by CORS (empty: no cross-origin browser access).
CORS_ORIGINS = configured_list("BOURSAMIND_CORS_ORIGINS")
# Admin routes and /control only from internal networks unless explicitly opened.
ADMIN_INTERNAL_ONLY = setting("BOURSAMIND_ADMIN_INTERNAL_ONLY", "1") != "0"
# Secure cookies for the /control session (disable only for plain-HTTP loopback use).
SECURE_COOKIES = setting("BOURSAMIND_SECURE_COOKIES", "1") != "0"
MAX_BODY_BYTES = configured_int("BOURSAMIND_MAX_BODY_BYTES", 64 * 1024, 1024, 10 * 1024 * 1024)
# Budget of one model-backed request (question, report); the client's lease outlives it.
REQUEST_TIMEOUT = configured_int("BOURSAMIND_REQUEST_TIMEOUT", 50, 5, 600)
