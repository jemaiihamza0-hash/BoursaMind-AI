"""Administration API (/admin), used by the /control console and by automation.

Authentication: an admin API key (Bearer) or the /control session obtained by exchanging that
key (HttpOnly, SameSite=Strict cookie; mutations echo the session's CSRF token). Admin routes
are reachable from the internal networks only unless BOURSAMIND_ADMIN_INTERNAL_ONLY=0.

Read-only over the corpus (the sync worker is its only writer); writes only the credential
store and the worker's request queue (COLLECTOR_ROOT/requests), which the worker consumes.
"""
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app import llm, services
from app.api import keys
from app.api.schemas import Strict
from app.api.security import SESSION_COOKIE, require_admin, session_cookie
from app.config import (COLLECTOR_ROOT, GENERATION, LLM_CONCURRENCY, OLLAMA_BASE_URL,
                        OLLAMA_EMBED_URL)
from app.ingestion.collector_sync import CORPUS, MODEL as EMBED_MODEL

router = APIRouter(prefix="/admin", tags=["Administration"])
admin = Depends(require_admin)
REQUESTS = COLLECTOR_ROOT / "requests"
Scope = Literal[tuple(keys.SCOPES)]


class Login(Strict):
    key: str = Field(min_length=10, max_length=120)


class ClientBody(Strict):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=400)
    owner: str = Field(min_length=1, max_length=120)
    kind: Literal["admin", "service", "external"]
    scopes: set[Scope] = Field(min_length=1, max_length=len(keys.SCOPES))
    rpm: int = Field(default=60, ge=1, le=600)
    daily: int = Field(default=2000, ge=1, le=200000)
    concurrency: int = Field(default=1, ge=1, le=4)


class QuotaBody(Strict):
    scopes: set[Scope] = Field(min_length=1, max_length=len(keys.SCOPES))
    rpm: int = Field(ge=1, le=600)
    daily: int = Field(ge=1, le=200000)
    concurrency: int = Field(ge=1, le=4)


class StatusBody(Strict):
    status: Literal["active", "suspended", "revoked"]


class KeyBody(Strict):
    scopes: set[Scope] | None = None
    days: int = Field(default=90, ge=1, le=365)


class SyncRequest(Strict):
    document: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    action: Literal["reprocess"] = "reprocess"


async def blocking(function, *args, **kwargs):
    try:
        return await run_in_threadpool(function, *args, **kwargs)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None


def actor(request: Request):
    return "key:" + request.state.usage["key_id"]


# --- Session (/control) --------------------------------------------------------------------

@router.post("/session", summary="Exchange an admin key for a /control session")
async def login(body: Login, request: Request, response: Response):
    session, csrf, expires, principal = await run_in_threadpool(keys.open_session, body.key, request.state.address)
    if principal["kind"] != "admin":
        raise keys.Denied(403, "Admin role required")
    session_cookie(response, session, expires - int(time.time()))
    return {"csrf": csrf, "expires": expires, "client": principal["client_name"]}


@router.delete("/session", status_code=204, summary="End the /control session")
async def logout(request: Request, response: Response, _=admin):
    await run_in_threadpool(keys.close_session, request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/whoami")
async def whoami(request: Request, _=admin):
    usage = request.state.usage
    return {"client": usage["client_name"], "client_id": usage["client_id"], "key_id": usage["key_id"]}


# --- Supervision ---------------------------------------------------------------------------

def _size(path: Path):
    if not path.exists():
        return None
    if path.is_file():
        return path.stat().st_size
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _memory():
    """Resident memory of this API process (MiB), when the platform exposes it."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            process = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / 2**20, 1)
            return None
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except (OSError, AttributeError, ValueError):
        return None
    return None


def resources():
    disk = shutil.disk_usage(COLLECTOR_ROOT if COLLECTOR_ROOT.exists() else COLLECTOR_ROOT.parent)
    return {"corpus_root": str(COLLECTOR_ROOT),
            "sizes_bytes": {name: _size(COLLECTOR_ROOT / name) for name in (
                "ingestion_catalog.sqlite", "vectors", "collector_financials.sqlite", "ocr_cache")},
            "disk": {"total": disk.total, "free": disk.free},
            "api_memory_mib": _memory(), "cpu_count": os.cpu_count()}


def worker_state():
    """Liveness of the sync worker from its progress checkpoint (written at every step)."""
    path = COLLECTOR_ROOT / "sync_progress.json"
    try:
        event = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - path.stat().st_mtime
    except (OSError, ValueError):
        return {"state": "unknown", "last_event": None}
    return {"state": "active" if age < 300 else "idle_or_stopped", "seconds_since_event": round(age),
            "last_event": {key: event.get(key) for key in ("phase", "at", "document", "metrics", "error")},
            "pending_requests": len(list(REQUESTS.glob("*.json"))) if REQUESTS.exists() else 0}


def credentials_summary():
    now = int(time.time())
    with keys.connect() as db:
        clients = dict(db.execute("SELECT kind || ':' || status, COUNT(*) FROM clients GROUP BY 1").fetchall())
        active_keys = db.execute("SELECT COUNT(*) FROM api_keys WHERE revoked IS NULL AND expires>?",
                                 (now,)).fetchone()[0]
        today = db.execute("""SELECT COUNT(*), COALESCE(SUM(admitted=0),0) FROM usage WHERE started>=?""",
                           (now - now % 86400,)).fetchone()
    return {"clients": clients, "active_keys": active_keys, "requests_today": today[0], "refused_today": today[1]}


@router.get("/overview", summary="Engine, models, Collector sync, corpus, financials, keys, resources")
async def overview(_=admin):
    corpus = services.corpus()
    try:
        sync = await run_in_threadpool(corpus.status)
    except (OSError, sqlite3.Error) as exc:
        sync = {"error": type(exc).__name__}
    try:
        build = (await run_in_threadpool(services.financials().coverage))["build"]
    except (FileNotFoundError, sqlite3.Error):
        build = None
    installed = await llm.models()
    return {
        "engine": {"generation": GENERATION, "chat_model": llm.MODEL, "embedding_model": EMBED_MODEL,
                   "ollama": {"chat_url_configured": bool(OLLAMA_BASE_URL),
                              "separate_embedding_host": OLLAMA_EMBED_URL != OLLAMA_BASE_URL,
                              "reachable": installed is not None},
                   "llm_slots": {"size": LLM_CONCURRENCY, "active": llm.slots.active, "waiting": llm.slots.waiting}},
        "models": installed,
        "worker": worker_state(), "sync": sync, "financials": build,
        "credentials": await run_in_threadpool(credentials_summary), "resources": await run_in_threadpool(resources)}


@router.get("/documents", summary="Catalog documents by status (read-only)")
async def documents(_=admin, status: str | None = Query(None, max_length=60), q: str | None = Query(None, max_length=100),
                    offset: int = Query(0, ge=0, le=1000000), limit: int = Query(50, ge=1, le=200)):
    sync = services.corpus().sync

    def read():
        with sync.reading() as db:
            sql = "SELECT document, version, status, metadata FROM collector_documents WHERE scope=?"
            args = [sync.scope]
            if status:
                sql += " AND status=?"
                args.append(status)
            if q:
                sql += " AND metadata LIKE ?"
                args.append("%" + q.replace("%", "") + "%")
            rows = db.execute(sql + " ORDER BY document LIMIT ? OFFSET ?", (*args, limit + 1, offset)).fetchall()
        items = []
        for ident, version, state, payload in rows[:limit]:
            meta = json.loads(payload)
            items.append({"document": ident, "version": version, "status": state, "kind": meta.get("kind"),
                          "title": meta.get("title"), "url": meta.get("url"),
                          "collector_extraction": meta.get("extraction_status")})
        return {"items": items, "more": len(rows) > limit}

    return await run_in_threadpool(read)


@router.get("/documents/{ident}", summary="One document: catalog row, last attempt, failures, wait")
async def document(ident: str, _=admin):
    sync = services.corpus().sync

    def read():
        with sync.reading() as db:
            row = db.execute("""SELECT version,status,collection,metadata FROM collector_documents
                WHERE scope=? AND document=?""", (sync.scope, ident)).fetchone()
            if not row:
                raise LookupError("Document not in the catalog")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            attempt = db.execute("""SELECT version,pipeline,status,detail,seconds,at FROM collector_attempts
                WHERE scope=? AND document=?""", (sync.scope, ident)).fetchone()
            failure = db.execute("""SELECT version,count,last_error,at FROM collector_failures
                WHERE scope=? AND document=?""", (sync.scope, ident)).fetchone()
            wait = (db.execute("SELECT version, since FROM collector_waits WHERE scope=? AND document=?",
                               (sync.scope, ident)).fetchone() if "collector_waits" in tables else None)
        return {"document": ident, "version": row[0], "status": row[1], "content": row[2],
                "metadata": json.loads(row[3]),
                "attempt": dict(zip(("version", "pipeline", "status", "detail", "seconds", "at"), attempt))
                if attempt else None,
                "failure": dict(zip(("version", "count", "last_error", "at"), failure)) if failure else None,
                "awaiting_since": wait[1] if wait else None}

    return await blocking(read)


@router.get("/errors", summary="Processing failures, quarantines and the last sync error")
async def errors(_=admin, limit: int = Query(100, ge=1, le=500)):
    sync = services.corpus().sync

    def read():
        with sync.reading() as db:
            failures = [dict(zip(("document", "version", "count", "last_error", "at"), row)) for row in db.execute(
                """SELECT document,version,count,last_error,at FROM collector_failures WHERE scope=?
                   ORDER BY at DESC LIMIT ?""", (sync.scope, limit))]
            quarantined = [dict(zip(("document", "status", "detail", "at"), row)) for row in db.execute(
                """SELECT d.document, d.status, a.detail, a.at FROM collector_documents d
                   LEFT JOIN collector_attempts a ON a.scope=d.scope AND a.document=d.document
                   WHERE d.scope=? AND (d.status LIKE 'quarantined:%' OR d.status='original_missing')
                   ORDER BY a.at DESC LIMIT ?""", (sync.scope, limit))]
        return {"failures": failures, "quarantined": quarantined}

    return await run_in_threadpool(read)


@router.get("/financials", summary="Financial coverage and build summary")
async def financial_coverage(_=admin):
    try:
        return await run_in_threadpool(services.financials().coverage)
    except FileNotFoundError:
        raise HTTPException(503, "Financial store not built") from None


@router.get("/financials/conflicts", summary="Contradictory values and failed identities")
async def conflicts(_=admin, issuer: str | None = Query(None, max_length=40),
                    severity: Literal["conflict", "discrepancy"] | None = None):
    try:
        return await run_in_threadpool(services.financials().inconsistencies, issuer.upper() if issuer else None,
                                       severity)
    except FileNotFoundError:
        raise HTTPException(503, "Financial store not built") from None


@router.post("/sync/requests", status_code=202, summary="Ask the sync worker to reprocess a document")
async def sync_request(body: SyncRequest, request: Request, _=admin):
    def write():
        REQUESTS.mkdir(parents=True, exist_ok=True)
        name = f"{time.time_ns()}-{body.document}.json"
        temporary = REQUESTS / (name + ".tmp")
        temporary.write_text(json.dumps({"document": body.document, "action": body.action,
                                         "by": actor(request), "at": time.time()}), encoding="utf-8")
        os.replace(temporary, REQUESTS / name)
        with keys.connect(write=True) as db:
            keys.audit(db, actor(request), "sync.request", body.document)
        return {"queued": name}

    return await run_in_threadpool(write)


# --- Clients, keys, quotas --------------------------------------------------------------------

def _client(db, client):
    row = db.execute("SELECT * FROM clients WHERE id=?", (client,)).fetchone()
    if not row:
        raise LookupError("Client not found")
    return dict(row)


@router.get("/clients", summary="Clients with active keys and today's usage")
async def clients(_=admin):
    def read():
        now = int(time.time())
        with keys.connect() as db:
            rows = db.execute("""SELECT c.*,
                (SELECT count(*) FROM api_keys k WHERE client_id=c.id AND revoked IS NULL AND expires>?) AS active_keys,
                (SELECT count(*) FROM usage WHERE client_id=c.id AND started>=? AND admitted=1) AS used_today,
                (SELECT max(started) FROM usage WHERE client_id=c.id) AS last_request
                FROM clients c ORDER BY created DESC, id""", (now, now - now % 86400)).fetchall()
        return {"items": [dict(row) for row in rows], "scopes": keys.SCOPES, "limits": keys.LIMITS}

    return await run_in_threadpool(read)


@router.post("/clients", status_code=201, summary="Create a client and its first key (token shown once)")
async def create_client(body: ClientBody, request: Request, _=admin):
    def write():
        with keys.connect(write=True) as db:
            client = keys.create_client(db, actor(request), name=body.name, owner=body.owner, kind=body.kind,
                                        scopes=body.scopes, rpm=body.rpm, daily=body.daily,
                                        concurrency=body.concurrency, description=body.description)
            issued = keys.issue(db, actor(request), client, body.scopes, 90)
            return _client(db, client) | {"key": issued}

    return await blocking(write)


@router.get("/clients/{client}", summary="One client: keys (no secret) and usage")
async def client_detail(client: str, _=admin):
    def read():
        now = int(time.time())
        with keys.connect() as db:
            row = _client(db, client)
            row["keys"] = [dict(k) for k in db.execute("""SELECT id,scopes,expires,revoked,last_used FROM api_keys
                WHERE client_id=? ORDER BY expires DESC""", (client,))]
            row["usage_by_day"] = [dict(u) for u in db.execute("""SELECT (started - started % 86400) AS day,
                COUNT(*) AS requests, SUM(admitted=0) AS refused, CAST(AVG(duration_ms) AS INTEGER) AS mean_ms,
                SUM(COALESCE(input_tokens,0)) AS input_tokens, SUM(COALESCE(output_tokens,0)) AS output_tokens
                FROM usage WHERE client_id=? AND started>=? GROUP BY day ORDER BY day DESC""",
                                                               (client, now - 30 * 86400))]
        return row

    return await blocking(read)


@router.put("/clients/{client}", summary="Change scopes and quotas")
async def update_client(client: str, body: QuotaBody, request: Request, _=admin):
    def write():
        with keys.connect(write=True) as db:
            row = _client(db, client)
            if row["status"] == "revoked":
                raise ValueError("Client is revoked")
            keys.check_grant(row["kind"], body.scopes, body.rpm, body.daily, body.concurrency)
            db.execute("UPDATE clients SET scopes=?, rpm=?, daily=?, concurrency=?, updated=? WHERE id=?",
                       (" ".join(sorted(body.scopes)), body.rpm, body.daily, body.concurrency, int(time.time()), client))
            # Keys never hold more than their client.
            for key_id, scopes in db.execute("SELECT id, scopes FROM api_keys WHERE client_id=? AND revoked IS NULL",
                                             (client,)).fetchall():
                kept = sorted(set(scopes.split()) & body.scopes)
                if not kept:
                    keys.revoke_key(db, actor(request), key_id)
                else:
                    db.execute("UPDATE api_keys SET scopes=? WHERE id=?", (" ".join(kept), key_id))
            keys.audit(db, actor(request), "client.quota", client)
            return _client(db, client)

    return await blocking(write)


@router.patch("/clients/{client}/status", summary="Suspend, reactivate or revoke (permanent) a client")
async def client_status(client: str, body: StatusBody, request: Request, _=admin):
    if client == request.state.usage["client_id"] and body.status != "active":
        raise HTTPException(409, "An administrator cannot disable its own client")

    def write():
        with keys.connect(write=True) as db:
            keys.set_client_status(db, actor(request), client, body.status)
            return _client(db, client)

    return await blocking(write)


@router.post("/clients/{client}/keys", status_code=201, summary="Issue a key (token shown once)")
async def issue_key(client: str, body: KeyBody, request: Request, _=admin):
    def write():
        with keys.connect(write=True) as db:
            scopes = body.scopes or set(_client(db, client)["scopes"].split())
            return keys.issue(db, actor(request), client, scopes, body.days)

    return await blocking(write)


@router.post("/keys/{key_id}/revoke", status_code=204, summary="Revoke a key and its sessions immediately")
async def revoke(key_id: str, request: Request, _=admin):
    if key_id == request.state.usage["key_id"]:
        raise HTTPException(409, "Use another admin key to revoke the current one")

    def write():
        with keys.connect(write=True) as db:
            if not keys.revoke_key(db, actor(request), key_id):
                raise LookupError("Active key not found")

    await blocking(write)


@router.get("/usage", summary="Requests by client and endpoint (last 7 days)")
async def usage(_=admin):
    def read():
        now = int(time.time())
        with keys.connect() as db:
            return [dict(row) for row in db.execute("""SELECT c.name AS client, c.kind, u.endpoint,
                COUNT(*) AS requests, SUM(u.admitted=0) AS refused, SUM(u.status>=500) AS errors,
                CAST(AVG(u.duration_ms) AS INTEGER) AS mean_ms, MAX(u.started) AS last
                FROM usage u JOIN clients c ON c.id=u.client_id WHERE u.started>=?
                GROUP BY c.id, u.endpoint ORDER BY requests DESC""", (now - 7 * 86400,))]

    return await run_in_threadpool(read)


@router.get("/audit", summary="Append-only audit trail")
async def audit(_=admin, limit: int = Query(100, ge=1, le=1000)):
    def read():
        with keys.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT actor, operation, target, timestamp, result FROM client_audit ORDER BY timestamp DESC LIMIT ?",
                (limit,))]

    return await run_in_threadpool(read)


@router.get("/vectors", summary="Vector corpus size (read under the store lock)")
async def vectors(_=admin):
    corpus = services.corpus()

    def read():
        with corpus.sync.lock():
            return {"collection": CORPUS, "passages": corpus.reader.client().get_collection(CORPUS).count()}

    return await run_in_threadpool(read)
