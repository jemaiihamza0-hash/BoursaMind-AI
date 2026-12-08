"""Administrator-only registry, key lifecycle and bounded usage slices."""
from typing import Literal
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .client_store import audit, connect, identifier, issue
from .client_gateway import run_analysis, run_grounded
from .control_session import browser_identity
from .financial_review_auth import ReviewDenied

router = APIRouter(prefix="/admin/client-api")
Scope = Literal["financial:analyze", "rag:query"]


def admin_session(request: Request):
    try:
        return browser_identity(request, {"administrator"})
    except ReviewDenied as exc:
        raise HTTPException(401, "Administrator session required") from exc


admin = Depends(admin_session)


class Client(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=400)
    owner: str = Field(min_length=1, max_length=120)
    scopes: set[Scope] = Field(min_length=1, max_length=2)
    rpm: int = Field(default=10, ge=1, le=120)
    daily: int = Field(default=100, ge=1, le=10000)
    concurrency: int = Field(default=1, ge=1, le=2)


class State(BaseModel):
    status: Literal["active", "suspended", "revoked"]


class KeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: set[Scope] = Field(min_length=1, max_length=2)
    days: int = Field(default=30, ge=1, le=365)
    overlap_seconds: int = Field(default=0, ge=0, le=86400)


def client_row(db, client):
    row = db.execute("SELECT * FROM clients WHERE id=?", (client,)).fetchone()
    if not row:
        raise HTTPException(404, "Client not found")
    return dict(row)


def config(body):
    return (body.name, body.description, body.owner, " ".join(sorted(body.scopes)),
            body.rpm, body.daily, body.concurrency)


@router.get("/clients")
def clients(auth=admin, offset: int = Query(0, ge=0, le=100000)):
    now = int(time.time())
    with connect() as db:
        rows = db.execute("""SELECT c.*,
            (SELECT count(*) FROM api_keys k WHERE client_id=c.id AND revoked IS NULL AND expires>?) AS active_keys,
            (SELECT count(*) FROM usage WHERE client_id=c.id AND started>=? AND admitted=1) AS used_today,
            (SELECT max(started) FROM usage WHERE client_id=c.id) AS last_request
            FROM clients c ORDER BY created DESC,id LIMIT 26 OFFSET ?""",
                          (now, now - now % 86400, offset)).fetchall()
    return {"items": [dict(row) for row in rows[:25]], "more": len(rows) > 25}


@router.post("/clients", status_code=201)
def create(body: Client, auth=admin):
    client, now = identifier(), int(time.time())
    with connect(write=True) as db:
        db.execute("""INSERT INTO clients(id,name,description,owner,scopes,rpm,daily,concurrency,status,created,updated)
            VALUES(?,?,?,?,?,?,?,?,'active',?,?)""", (client, *config(body), now, now))
        audit(db, auth[1].subject, "client.create", client)
        return client_row(db, client)


@router.get("/clients/{client}")
def detail(client: str, auth=admin, offset: int = Query(0, ge=0, le=100000),
           preferred_key: str = Query("", pattern="^(?:[a-f0-9]{32})?$")):
    now = int(time.time())
    with connect() as db:
        row = client_row(db, client)
        keys = db.execute("""SELECT id,scopes,expires,revoked,last_used FROM api_keys
            WHERE client_id=? ORDER BY (id=?) DESC,expires DESC,id LIMIT 26 OFFSET ?""",
                          (client, preferred_key, offset)).fetchall()
        daily = db.execute("SELECT count(*) FROM usage WHERE client_id=? AND started>=? AND admitted=1",
                           (client, now - now % 86400)).fetchone()[0]
        latest = db.execute("SELECT max(started) FROM usage WHERE client_id=?", (client,)).fetchone()[0]
    return row | {"keys": [dict(k) for k in keys[:25]], "more": len(keys) > 25,
                  "used_today": daily, "last_request": latest}


@router.put("/clients/{client}")
def update(client: str, body: Client, auth=admin):
    with connect(write=True) as db:
        previous = client_row(db, client)
        if previous["status"] == "revoked":
            raise HTTPException(409, "Client is revoked")
        db.execute("""UPDATE clients SET name=?,description=?,owner=?,scopes=?,rpm=?,daily=?,
                   concurrency=?,updated=? WHERE id=?""", (*config(body), int(time.time()), client))
        result = client_row(db, client)
        audit(db, auth[1].subject, "client.update", client)
        if result["scopes"] != previous["scopes"]:
            audit(db, auth[1].subject, "client.scopes", client)
        if any(result[k] != previous[k] for k in ("rpm", "daily", "concurrency")):
            audit(db, auth[1].subject, "client.quota", client)
        return result


@router.patch("/clients/{client}/status")
def state(client: str, body: State, auth=admin):
    now = int(time.time())
    with connect(write=True) as db:
        previous = client_row(db, client)
        if previous["status"] == "revoked":
            raise HTTPException(409, "Revocation is permanent")
        db.execute("UPDATE clients SET status=?,updated=? WHERE id=?", (body.status, now, client))
        if body.status == "revoked":
            db.execute("UPDATE api_keys SET revoked=? WHERE client_id=? AND revoked IS NULL", (now, client))
        audit(db, auth[1].subject, f"client.{body.status}", client)
        return client_row(db, client)


def make_key(db, client, body, now):
    row = client_row(db, client)
    if row["status"] != "active" or not body.scopes <= set(row["scopes"].split()):
        raise HTTPException(409, "Key requires an active client and permitted scopes")
    return issue(db, client, " ".join(sorted(body.scopes)), now + body.days * 86400)


@router.post("/clients/{client}/keys", status_code=201)
def create_key(client: str, body: KeyRequest, auth=admin):
    with connect(write=True) as db:
        result = make_key(db, client, body, int(time.time()))
        audit(db, auth[1].subject, "key.create", result["key_id"])
        return result


@router.post("/clients/{client}/keys/{key}/revoke", status_code=204)
def revoke_key(client: str, key: str, auth=admin):
    with connect(write=True) as db:
        if not db.execute("UPDATE api_keys SET revoked=? WHERE id=? AND client_id=? AND revoked IS NULL",
                          (int(time.time()), key, client)).rowcount:
            raise HTTPException(404, "Active key not found")
        audit(db, auth[1].subject, "key.revoke", key)


@router.post("/clients/{client}/keys/{key}/rotate", status_code=201)
def rotate_key(client: str, key: str, body: KeyRequest, auth=admin):
    now = int(time.time())
    with connect(write=True) as db:
        if not db.execute("""UPDATE api_keys SET expires=min(expires,?)
            WHERE id=? AND client_id=? AND revoked IS NULL AND expires>?""",
                          (now + body.overlap_seconds, key, client, now)).rowcount:
            raise HTTPException(404, "Active key not found")
        result = make_key(db, client, body, now)
        audit(db, auth[1].subject, "key.rotate", key)
        audit(db, auth[1].subject, "key.create", result["key_id"])
        return result


@router.get("/usage")
def usage(auth=admin, days: int = Query(7, ge=1, le=90),
          client: str = Query("", max_length=40), endpoint: str = Query("", max_length=80),
          model: str = Query("", max_length=100), status: int | None = Query(None, ge=100, le=599),
          request_id: str = Query("", pattern="^(?:[a-f0-9]{32})?$")):
    where = """ WHERE started>=? AND (?='' OR client_id=?) AND (?='' OR endpoint=?)
                      AND (?='' OR model=?) AND (? IS NULL OR status=?)
                      AND (?='' OR id=?)"""
    now = int(time.time())
    args = (now - days * 86400, client, client, endpoint, endpoint, model, model, status, status,
            request_id, request_id)
    with connect() as db:
        buckets = {}
        for label, column in {"client": "client_id", "key": "key_id", "endpoint": "endpoint",
                              "model": "model", "day": "date(started,'unixepoch')", "status": "status"}.items():
            rows = db.execute(f"SELECT {column} AS label,count(*) AS requests FROM usage"
                              + where + " GROUP BY label ORDER BY requests DESC,label LIMIT 100", args)
            buckets[label] = [dict(row) for row in rows]
        totals = db.execute("""SELECT count(*) AS requests,coalesce(sum(started>=?),0) AS requests_today,
            sum(status BETWEEN 200 AND 299) AS succeeded,
            sum(status>=400) AS failed,sum(status=429) AS throttled,avg(duration_ms) AS latency_ms,
            sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens,
            count(input_tokens) AS measured_inputs,count(output_tokens) AS measured_outputs FROM usage""" + where,
                            (now - now % 86400, *args)).fetchone()
        rows = db.execute("""SELECT id,client_id,key_id,endpoint,model,started,status,
            (SELECT name FROM clients c WHERE c.id=usage.client_id) AS client_name,
            duration_ms,input_tokens,output_tokens,
            CASE WHEN input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                 THEN input_tokens+output_tokens END AS total_tokens,
            CASE WHEN status=429 THEN 'rate_limited' WHEN status=403 THEN 'scope_denied'
                 WHEN status>=500 THEN 'service_error' WHEN status>=400 THEN 'request_error'
            END AS error_category FROM usage""" + where + " ORDER BY started DESC,id LIMIT 25", args)
        return {"totals": dict(totals), "groups": buckets, "recent": [dict(row) for row in rows]}


@router.get("/audit")
def audit_events(auth=admin, offset: int = Query(0, ge=0, le=100000)):
    with connect() as db:
        rows = db.execute("SELECT * FROM client_audit ORDER BY timestamp DESC,rowid DESC LIMIT 26 OFFSET ?",
                          (offset,)).fetchall()
    return {"items": [dict(row) for row in rows[:25]], "more": len(rows) > 25}


@router.post("/clients/{client}/keys/{key}/test/{feature}")
async def test_connection(client: str, key: str, feature: Literal["analysis", "documents"],
                          request: Request, auth=admin):
    operation = run_analysis if feature == "analysis" else run_grounded
    return await operation(request, (client, key))
