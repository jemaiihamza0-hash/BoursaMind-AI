"""Version-one client API. Human identities are not consulted here."""
import asyncio
import logging
import os
import re
import sqlite3
from time import perf_counter

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import ollama_client
from .client_store import admit, finish
from .financial_engine import calculate_financials
from .schemas import ChatInput, FinancialInput

router = APIRouter(prefix="/api/v1")
LOGGER = logging.getLogger(__name__)
MAX_BODY = 16384


def result(status, request_id, data, retry=None):
    headers = {"Cache-Control": "no-store"}
    if request_id:
        headers["X-Request-ID"] = request_id
    if retry:
        headers["Retry-After"] = str(retry)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"request_id": request_id} | data, status_code=status, headers=headers)


async def read_body(request, schema):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Request exceeds 16 KiB")
        body.extend(chunk)
    return schema.model_validate_json(body, extra="forbid")


async def gateway(request, scope, endpoint, schema, operation, model=None, expected=None):
    raw = request.headers.get("authorization", "")
    scheme, _, credential = raw.partition(" ")
    if scheme.lower() != "bearer" or len(raw) > 128:
        if not raw and "x-api-key" in request.headers:
            return result(401, None, {"error": "Use Authorization: Bearer instead of X-API-Key"})
        return result(401, None, {"error": "Client API key required"})
    try:
        request_id, denied, retry = await run_in_threadpool(admit, credential, scope, endpoint, model, expected)
    except HTTPException as exc:
        return result(exc.status_code, None, {"error": exc.detail})
    except sqlite3.Error:
        return result(503, None, {"error": "Client catalog unavailable"})
    if denied:
        return result(denied, request_id, {"error": "Scope denied" if denied == 403 else "Client limit reached",
                                          "quota_consumed": False}, retry)
    started = perf_counter()
    counts = []
    token = ollama_client.usage_sink.set(counts)
    status = 500
    try:
        async with asyncio.timeout(50):
            body = await read_body(request, schema)
            data = await operation(body)
        status = 200
    except ValidationError:
        status, data = 422, {"error": "Invalid request body"}
    except TimeoutError:
        status, data = 504, {"error": "Request timed out"}
    except HTTPException as exc:
        status = exc.status_code
        data = {"error": exc.detail if status in {413, 415} else "Requested service is unavailable"}
    except asyncio.CancelledError:
        status = 499
        raise
    except Exception:
        LOGGER.exception("Client request %s failed", request_id)
        data = {"error": "Request could not be completed"}
    finally:
        duration = round((perf_counter()-started)*1000)
        ollama_client.usage_sink.reset(token)
        try:
            await run_in_threadpool(finish, request_id, status, duration,
                                    (counts + [None, None])[:2])
        except sqlite3.Error:
            status, data = 503, {"error": "Usage accounting unavailable"}
    return result(status, request_id, data | {"duration_ms": duration, "quota_consumed": True})


@router.post("/financial/analyze")
async def analyze(request: Request):
    return await run_analysis(request)


async def run_analysis(request: Request, expected=None):
    async def operation(body):
        calculated = calculate_financials(body).model_dump(mode="json")
        # Reject non-finite derived values before recording a successful response.
        import json
        json.dumps(calculated, allow_nan=False)
        return {"evidence_status": "unverified_client_inputs", "result": calculated}
    return await gateway(request, "financial:analyze", "financial/analyze", FinancialInput,
                         operation, expected=expected)


@router.post("/rag/query")
async def grounded(request: Request):
    return await run_grounded(request)


async def run_grounded(request: Request, expected=None):
    async def operation(body):
        from .main import grounded_answer

        allowed = {value.strip().lower() for value in os.getenv("BOURSAMIND_CLIENT_RAG_SHA256", "").split(",")
                   if re.fullmatch(r"[0-9a-fA-F]{64}", value.strip())}
        answer = await grounded_answer(body, allowed) if allowed else None
        if answer is None:
            return {"evidence_status": "unavailable", "result": None}
        return {"evidence_status": answer.evidence_status or "ai_interpretation_of_document_excerpts",
                "result": answer.model_dump(mode="json")}
    return await gateway(request, "rag:query", "rag/query", ChatInput, operation,
                         ollama_client.MODEL, expected)
