import os
from contextvars import ContextVar
import httpx
from dotenv import load_dotenv
load_dotenv()

BASE = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen3.5:9b-q4_K_M")
CONTEXT = int(os.getenv("OLLAMA_CONTEXT", "4096"))
TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180"))
usage_sink: ContextVar[list | None] = ContextVar("ollama_usage_sink", default=None)
timing_sink: ContextVar[list | None] = ContextVar("ollama_timing_sink", default=None)

async def chat(system: str, user: str, format_schema: dict | None = None, *,
               think: bool | None = None, num_predict: int | None = None) -> str:
    payload = {
        "model": MODEL,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0, "num_ctx": CONTEXT},
    }
    if format_schema is not None:
        payload["format"] = format_schema
    if think is not None:
        payload["think"] = think
    if num_predict is not None:
        payload["options"]["num_predict"] = num_predict
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            from .llm_release_policy import candidate_release

            release = candidate_release()
            data = None
            if release:
                model, digest = release
                try:
                    tags = await client.get(f"{BASE}/api/tags", timeout=3)
                    tags.raise_for_status()
                    if any(item.get("name") == model and item.get("digest") == digest
                           for item in tags.json()["models"]):
                        served = await client.post(f"{BASE}/api/chat", json=payload | {"model": model})
                        served.raise_for_status()
                        candidate = served.json()
                        if isinstance(candidate["message"]["content"], str):
                            data = candidate
                except (httpx.HTTPError, KeyError, ValueError, AttributeError, TypeError):
                    pass
            if data is None:
                response = await client.post(f"{BASE}/api/chat", json=payload)
                response.raise_for_status()
                data = response.json()
    except httpx.HTTPError as exc:
        timings = timing_sink.get()
        if timings is not None:
            timings.append({"error": type(exc).__name__})
        raise
    timings = timing_sink.get()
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

async def available() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.get(f"{BASE}/api/tags")
            return resp.status_code == 200
    except httpx.HTTPError:
        return False
