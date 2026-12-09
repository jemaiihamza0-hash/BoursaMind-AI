"""Generation client (Ollama API, local or self-hosted). The model only explains results the
engine computed or excerpts the retriever selected: it is never the source of a figure.

BOURSAMIND_GENERATION=off disables generation entirely (extractive mode)."""
import asyncio
from contextvars import ContextVar

import httpx

from app.config import CHAT_CONTEXT, CHAT_MODEL, CHAT_TIMEOUT, GENERATION, LLM_CONCURRENCY, OLLAMA_BASE_URL

BASE = OLLAMA_BASE_URL
MODEL = CHAT_MODEL
ENABLED = GENERATION == "ollama"
usage_sink: ContextVar[list | None] = ContextVar("ollama_usage_sink", default=None)
timing_sink: ContextVar[list | None] = ContextVar("ollama_timing_sink", default=None)


class GenerationDisabled(RuntimeError):
    pass


class _Slots:
    """Bounded generation slots, created lazily inside the running event loop."""

    def __init__(self, size: int):
        self.size = size
        self.waiting = 0
        self.active = 0
        self._semaphore: asyncio.Semaphore | None = None

    async def __aenter__(self):
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.size)
        self.waiting += 1
        try:
            await self._semaphore.acquire()
        finally:
            self.waiting -= 1
        self.active += 1

    async def __aexit__(self, *_):
        self.active -= 1
        self._semaphore.release()


slots = _Slots(LLM_CONCURRENCY)


async def chat(system: str, user: str, format_schema: dict | None = None, *,
               think: bool | None = None, num_predict: int | None = None) -> str:
    """One deterministic (temperature 0) chat completion. Calls queue behind
    BOURSAMIND_LLM_CONCURRENCY slots so a CPU host is never oversubscribed."""
    if not ENABLED:
        raise GenerationDisabled("Generation is disabled (BOURSAMIND_GENERATION=off)")
    payload = {
        "model": MODEL,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0, "num_ctx": CHAT_CONTEXT},
    }
    if format_schema is not None:
        payload["format"] = format_schema
    if think is not None:
        payload["think"] = think
    if num_predict is not None:
        payload["options"]["num_predict"] = num_predict
    timings = timing_sink.get()
    try:
        async with slots, httpx.AsyncClient(timeout=CHAT_TIMEOUT, trust_env=False) as client:
            response = await client.post(f"{BASE}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        if timings is not None:
            timings.append({"error": type(exc).__name__})
        raise
    if timings is not None:
        timings.append({field: data.get(field) for field in (
            "total_duration", "load_duration", "prompt_eval_duration", "eval_duration",
            "prompt_eval_count", "eval_count",
        )})
    sink = usage_sink.get()
    if sink is not None:
        for field in ("prompt_eval_count", "eval_count"):
            value = data.get(field)
            sink.append(value if type(value) is int and 0 <= value < 2**31 else None)
    return data["message"]["content"]


async def models() -> list[dict] | None:
    """Installed Ollama models (name, size, digest), or None when Ollama is unreachable."""
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.get(f"{BASE}/api/tags")
            response.raise_for_status()
            return [{"name": item.get("name"), "size": item.get("size"), "digest": item.get("digest")}
                    for item in response.json().get("models", [])]
    except (httpx.HTTPError, ValueError):
        return None
