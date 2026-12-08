"""Separate client credentials, transactional admission and usage accounting."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import hmac
import os
import secrets
import sqlite3
import time

from fastapi import HTTPException
from app.config import CLIENT_DB

SCOPES = {"financial:analyze", "rag:query"}
DEFAULT_PATH = CLIENT_DB
SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL, owner TEXT NOT NULL,
 status TEXT NOT NULL, scopes TEXT NOT NULL, rpm INTEGER NOT NULL, daily INTEGER NOT NULL,
 concurrency INTEGER NOT NULL, created INTEGER NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys(
 id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(id), verifier TEXT NOT NULL,
 scopes TEXT NOT NULL, expires INTEGER NOT NULL, revoked INTEGER, last_used INTEGER);
CREATE INDEX IF NOT EXISTS api_keys_client ON api_keys(client_id);
CREATE TABLE IF NOT EXISTS usage(
 id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(id),
 key_id TEXT NOT NULL REFERENCES api_keys(id), endpoint TEXT NOT NULL,
 model TEXT, started INTEGER NOT NULL, admitted INTEGER NOT NULL, lease INTEGER,
 status INTEGER, duration_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER);
CREATE INDEX IF NOT EXISTS usage_client_time ON usage(client_id,started);
CREATE INDEX IF NOT EXISTS usage_time ON usage(started);
CREATE INDEX IF NOT EXISTS usage_live ON usage(lease) WHERE status IS NULL AND lease IS NOT NULL;
CREATE TABLE IF NOT EXISTS client_audit(
 id TEXT PRIMARY KEY, actor TEXT NOT NULL, operation TEXT NOT NULL, target TEXT NOT NULL,
 timestamp INTEGER NOT NULL, result TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS client_audit_no_update BEFORE UPDATE ON client_audit
 BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS client_audit_no_delete BEFORE DELETE ON client_audit
 BEGIN SELECT RAISE(ABORT,'append-only'); END;
"""


def identifier():
    return secrets.token_hex(16)


@contextmanager
def connect(*, write=False):
    path = Path(os.getenv("BOURSAMIND_CLIENT_DB", str(DEFAULT_PATH)))
    db = sqlite3.connect(path, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='client_audit_no_delete'").fetchone():
            db.executescript(SCHEMA)
        if write:
            db.execute("BEGIN IMMEDIATE")
        with db:
            yield db
    finally:
        db.close()


def audit(db, actor, operation, target):
    db.execute("INSERT INTO client_audit VALUES(?,?,?,?,?,?)",
               (identifier(), actor, operation, target, int(time.time()), "success"))


def issue(db, client, scopes, expires):
    key_id = identifier()
    token = f"bm9_{key_id}.{secrets.token_urlsafe(32)}"
    verifier = sha256(token.encode()).hexdigest()
    db.execute("INSERT INTO api_keys VALUES(?,?,?,?,?,NULL,NULL)",
               (key_id, client, verifier, scopes, expires))
    return {"key_id": key_id, "token": token, "expires": expires}


def admit(token, scope, endpoint, model, expected=None):
    prefix, _, secret = token.partition(".")
    if not prefix.startswith("bm9_") or len(prefix) != 36 or len(secret) != 43:
        raise HTTPException(401, "Invalid client credential")
    key_id = prefix[4:]
    now = int(time.time())
    request_id = identifier()
    with connect(write=True) as db:
        key = db.execute("""SELECT k.*, c.status AS client_status,c.scopes AS client_scopes,
            c.rpm,c.daily,c.concurrency FROM api_keys k JOIN clients c ON c.id=k.client_id
            WHERE k.id=?""", (key_id,)).fetchone()
        if not key or not hmac.compare_digest(key["verifier"], sha256(token.encode()).hexdigest()):
            raise HTTPException(401, "Invalid client credential")
        if expected is not None and (key["client_id"], key_id) != expected:
            raise HTTPException(401, "Invalid client credential")
        if key["revoked"] is not None or key["expires"] <= now or key["client_status"] != "active":
            raise HTTPException(401, "Inactive client credential")
        client_id = key["client_id"]
        status, retry = None, None
        if scope not in key["scopes"].split() or scope not in key["client_scopes"].split():
            status = 403
        else:
            day = now - now % 86400
            daily, minute, live = db.execute("""SELECT coalesce(sum(started>=?),0),
                coalesce(sum(started>?),0),coalesce(sum(status IS NULL AND lease>?),0)
                FROM usage WHERE client_id=? AND started>=? AND admitted=1""",
                (day, now - 60, now, client_id, min(day, now - 60))).fetchone()
            if daily >= key["daily"]:
                status, retry = 429, 86400 - now % 86400
            elif minute >= key["rpm"]:
                status, retry = 429, 60
            elif model and (live >= key["concurrency"] or db.execute(
                    "SELECT count(*) FROM usage WHERE status IS NULL AND lease>?", (now,)).fetchone()[0] >= 2):
                status, retry = 429, 5
        db.execute("""INSERT INTO usage(id,client_id,key_id,endpoint,model,started,admitted,lease,status)
            VALUES(?,?,?,?,?,?,?,?,?)""",
                   (request_id, client_id, key_id, endpoint, model, now, int(status is None),
                    now + 65 if model and status is None else None, status))
        db.execute("UPDATE api_keys SET last_used=? WHERE id=?", (now, key_id))
    return request_id, status, retry


def finish(request_id, status, duration, counts):
    with connect(write=True) as db:
        db.execute("""UPDATE usage SET status=?,duration_ms=?,input_tokens=?,output_tokens=?
                      WHERE id=? AND status IS NULL""",
                   (status, duration, counts[0], counts[1], request_id))
