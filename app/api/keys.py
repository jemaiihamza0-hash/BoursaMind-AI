"""The single credential store of BoursaMind AI (client_api.sqlite): clients, API keys,
quotas, usage accounting, admin sessions and an append-only audit trail.

Roles are carried by the client kind:
- admin: administrators; only the `admin` scope, isolated from data scopes.
- service: internal consumers (BoursaMind Platform), higher quotas.
- external: third-party clients, lower quotas.

A token is `bm9_<key id>.<secret>`; only its SHA-256 is stored, compared in constant time.
Admission is transactional: scope, revocation, expiry, per-minute and per-day quotas and the
number of concurrent model requests are checked and the usage row is written in one
IMMEDIATE transaction. Revoking a key (or a client) is immediate and also ends its sessions.

The command line (`python -m app.api.keys ...`) is the out-of-band root of trust: it creates
the first admin key. A token is printed once and never stored.
"""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import argparse
import hmac
import json
import os
import secrets
import sqlite3
import sys
import time

from app.config import CLIENT_DB, REQUEST_TIMEOUT, setting

SCOPES = {
    "rag:query": "Questions/réponses (moteur financier puis extraits cités)",
    "search:read": "Recherche documentaire, documents, émetteurs, citations",
    "financial:read": "États financiers, indicateurs, ratios, historiques, comparaisons, secteurs",
    "financial:analyze": "Calcul déterministe sur des chiffres fournis par le client",
    "reports:generate": "Analyse de rapport annuel (chiffres, position sectorielle, synthèse)",
    "status:read": "Statistiques du corpus et état de synchronisation",
    "admin": "Administration (clés, quotas, supervision)",
}
DATA_SCOPES = set(SCOPES) - {"admin"}
KINDS = ("admin", "service", "external")
# Upper bounds an administrator may grant per kind: requests/minute, requests/day, concurrent model calls.
LIMITS = {"admin": (120, 20000, 2), "service": (600, 200000, 4), "external": (120, 10000, 2)}
# Concurrent model-backed requests admitted across all clients (generation queues behind them).
MODEL_QUEUE = max(1, min(32, int(setting("BOURSAMIND_MODEL_QUEUE", "4"))))
LEASE_SECONDS = REQUEST_TIMEOUT + 15
SESSION_SECONDS = 8 * 3600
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
# Additive migrations (PRAGMA user_version). Existing rows and keys stay valid.
MIGRATIONS = {
    1: """
ALTER TABLE clients ADD COLUMN kind TEXT NOT NULL DEFAULT 'external';
CREATE TABLE IF NOT EXISTS admin_sessions(
 id TEXT PRIMARY KEY, key_id TEXT NOT NULL REFERENCES api_keys(id), csrf TEXT NOT NULL,
 created INTEGER NOT NULL, expires INTEGER NOT NULL, revoked INTEGER, address TEXT);
CREATE INDEX IF NOT EXISTS admin_sessions_key ON admin_sessions(key_id);
""",
}
VERSION = max(MIGRATIONS)


class Denied(Exception):
    """Admission refused: HTTP status, public message, optional Retry-After seconds."""

    def __init__(self, status, message, retry=None, request_id=None):
        super().__init__(message)
        self.status, self.message, self.retry, self.request_id = status, message, retry, request_id


def identifier():
    return secrets.token_hex(16)


def database_path() -> Path:
    return Path(os.getenv("BOURSAMIND_CLIENT_DB") or CLIENT_DB)


def migrate(db):
    """Create or upgrade the schema in one IMMEDIATE transaction (idempotent)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        for statement in filter(str.strip, SCHEMA.split(";\n")):
            db.execute(statement)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        for number in sorted(n for n in MIGRATIONS if n > version):
            for statement in filter(str.strip, MIGRATIONS[number].split(";\n")):
                db.execute(statement)
            db.execute(f"PRAGMA user_version={number}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


_ready: set[str] = set()


@contextmanager
def connect(*, write=False):
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        if str(path) not in _ready:
            if db.execute("PRAGMA user_version").fetchone()[0] < VERSION or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='client_audit_no_delete'").fetchone():
                migrate(db)
            _ready.add(str(path))
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
    finally:
        db.close()


def audit(db, actor, operation, target, result="success"):
    db.execute("INSERT INTO client_audit VALUES(?,?,?,?,?,?)",
               (identifier(), actor, operation, target, int(time.time()), result))


def verifier(token):
    return sha256(token.encode()).hexdigest()


def check_grant(kind, scopes, rpm, daily, concurrency):
    """Validate a client's grant against its kind. Raises ValueError."""
    if kind not in KINDS:
        raise ValueError("Unknown client kind")
    scopes = set(scopes)
    if not scopes or not scopes <= set(SCOPES):
        raise ValueError("Unknown scope")
    if (kind == "admin") != (scopes == {"admin"}) or (kind != "admin" and "admin" in scopes):
        raise ValueError("The admin scope is reserved to admin clients, which hold no other scope")
    top = LIMITS[kind]
    if not (1 <= rpm <= top[0] and 1 <= daily <= top[1] and 1 <= concurrency <= top[2]):
        raise ValueError(f"Quotas for {kind} clients: rpm<={top[0]}, daily<={top[1]}, concurrency<={top[2]}")


def create_client(db, actor, *, name, owner, kind, scopes, rpm, daily, concurrency, description=""):
    check_grant(kind, scopes, rpm, daily, concurrency)
    client, now = identifier(), int(time.time())
    db.execute("""INSERT INTO clients(id,name,description,owner,status,scopes,rpm,daily,concurrency,created,updated,kind)
        VALUES(?,?,?,?,'active',?,?,?,?,?,?,?)""",
               (client, name, description, owner, " ".join(sorted(scopes)), rpm, daily, concurrency, now, now, kind))
    audit(db, actor, "client.create", client)
    return client


def issue(db, actor, client, scopes, days):
    row = db.execute("SELECT status, scopes FROM clients WHERE id=?", (client,)).fetchone()
    if not row or row["status"] != "active" or not set(scopes) <= set(row["scopes"].split()) or not scopes:
        raise ValueError("A key requires an active client and scopes the client holds")
    if not 1 <= days <= 365:
        raise ValueError("Key lifetime must be between 1 and 365 days")
    key_id = identifier()
    token = f"bm9_{key_id}.{secrets.token_urlsafe(32)}"
    expires = int(time.time()) + days * 86400
    db.execute("INSERT INTO api_keys VALUES(?,?,?,?,?,NULL,NULL)",
               (key_id, client, verifier(token), " ".join(sorted(scopes)), expires))
    audit(db, actor, "key.create", key_id)
    return {"key_id": key_id, "token": token, "expires": expires}


def revoke_key(db, actor, key_id):
    now = int(time.time())
    changed = db.execute("UPDATE api_keys SET revoked=? WHERE id=? AND revoked IS NULL", (now, key_id)).rowcount
    db.execute("UPDATE admin_sessions SET revoked=? WHERE key_id=? AND revoked IS NULL", (now, key_id))
    if changed:
        audit(db, actor, "key.revoke", key_id)
    return bool(changed)


def set_client_status(db, actor, client, status):
    now = int(time.time())
    row = db.execute("SELECT status FROM clients WHERE id=?", (client,)).fetchone()
    if not row:
        raise LookupError("Client not found")
    if row["status"] == "revoked":
        raise ValueError("Revocation is permanent")
    db.execute("UPDATE clients SET status=?, updated=? WHERE id=?", (status, now, client))
    if status == "revoked":
        db.execute("UPDATE api_keys SET revoked=? WHERE client_id=? AND revoked IS NULL", (now, client))
    if status != "active":
        db.execute("""UPDATE admin_sessions SET revoked=? WHERE revoked IS NULL
                      AND key_id IN (SELECT id FROM api_keys WHERE client_id=?)""", (now, client))
    audit(db, actor, f"client.{status}", client)


def parse_token(token):
    prefix, _, secret = (token or "").partition(".")
    if not prefix.startswith("bm9_") or len(prefix) != 36 or len(secret) != 43 \
            or not all(c in "0123456789abcdef" for c in prefix[4:]):
        return None
    return prefix[4:]


def _key(db, key_id):
    return db.execute("""SELECT k.*, c.status AS client_status, c.scopes AS client_scopes, c.kind,
        c.name AS client_name, c.rpm, c.daily, c.concurrency FROM api_keys k
        JOIN clients c ON c.id=k.client_id WHERE k.id=?""", (key_id,)).fetchone()


def _admit(db, key, scope, endpoint, model, now):
    """Quota checks and usage row for an authenticated key, inside the caller's transaction."""
    request_id = identifier()
    client_id = key["client_id"]
    status, retry, message = None, None, None
    if scope not in key["scopes"].split() or scope not in key["client_scopes"].split():
        status, message = 403, "Scope denied"
    else:
        day = now - now % 86400
        daily, minute, live = db.execute("""SELECT coalesce(sum(started>=?),0),
            coalesce(sum(started>?),0),coalesce(sum(status IS NULL AND lease>?),0)
            FROM usage WHERE client_id=? AND started>=? AND admitted=1""",
                                         (day, now - 60, now, client_id, min(day, now - 60))).fetchone()
        if daily >= key["daily"]:
            status, retry, message = 429, 86400 - now % 86400, "Daily quota reached"
        elif minute >= key["rpm"]:
            status, retry, message = 429, 60, "Rate limit reached"
        elif model and live >= key["concurrency"]:
            status, retry, message = 429, 5, "Concurrent request limit reached"
        elif model and db.execute("SELECT count(*) FROM usage WHERE status IS NULL AND lease>?",
                                  (now,)).fetchone()[0] >= MODEL_QUEUE:
            status, retry, message = 429, 5, "Model capacity reached"
    db.execute("""INSERT INTO usage(id,client_id,key_id,endpoint,model,started,admitted,lease,status)
        VALUES(?,?,?,?,?,?,?,?,?)""",
               (request_id, client_id, key["id"], endpoint, model, now, int(status is None),
                now + LEASE_SECONDS if model and status is None else None, status))
    db.execute("UPDATE api_keys SET last_used=? WHERE id=?", (now, key["id"]))
    if status:
        return Denied(status, message, retry, request_id)
    return {"request_id": request_id, "client_id": client_id, "key_id": key["id"], "kind": key["kind"],
            "client_name": key["client_name"], "scopes": set(key["scopes"].split())}


def _usable(key, now):
    return (key is not None and key["revoked"] is None and key["expires"] > now
            and key["client_status"] == "active")


def admit(token, scope, endpoint, model=None):
    """Authenticate a bearer token and admit one request. Raises Denied (401/403/429)."""
    key_id = parse_token(token)
    if key_id is None:
        raise Denied(401, "Invalid client credential")
    now = int(time.time())
    with connect(write=True) as db:
        key = _key(db, key_id)
        if key is None or not hmac.compare_digest(key["verifier"], verifier(token)):
            raise Denied(401, "Invalid client credential")
        if not _usable(key, now):
            raise Denied(401, "Inactive client credential")
        result = _admit(db, key, scope, endpoint, model, now)
    if isinstance(result, Denied):  # the refused request stays recorded
        raise result
    return result


def admit_session(session_token, endpoint, csrf=None):
    """Admit an admin request carried by a /control session cookie. Mutating requests must echo
    the session's CSRF token."""
    now = int(time.time())
    with connect(write=True) as db:
        row = db.execute("SELECT * FROM admin_sessions WHERE id=?", (verifier(session_token or ""),)).fetchone()
        if row is None or row["revoked"] is not None or row["expires"] <= now:
            raise Denied(401, "Admin session required")
        if csrf is not None and not hmac.compare_digest(row["csrf"], csrf):
            raise Denied(403, "Invalid CSRF token")
        key = _key(db, row["key_id"])
        if not _usable(key, now):
            raise Denied(401, "Admin session required")
        result = _admit(db, key, "admin", endpoint, None, now)
    if isinstance(result, Denied):
        raise result
    return result


def open_session(token, address):
    """Exchange an admin key for a session: (session token, csrf token, expiry)."""
    principal = admit(token, "admin", "admin/session")
    session, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), int(time.time())
    with connect(write=True) as db:
        db.execute("INSERT INTO admin_sessions VALUES(?,?,?,?,?,NULL,?)",
                   (verifier(session), principal["key_id"], csrf, now, now + SESSION_SECONDS, address))
        db.execute("DELETE FROM admin_sessions WHERE expires<? OR revoked<?", (now - 86400, now - 86400))
        audit(db, principal["key_id"], "session.open", principal["client_id"])
    return session, csrf, now + SESSION_SECONDS, principal


def close_session(session_token):
    with connect(write=True) as db:
        row = db.execute("SELECT key_id FROM admin_sessions WHERE id=? AND revoked IS NULL",
                         (verifier(session_token or ""),)).fetchone()
        if row:
            db.execute("UPDATE admin_sessions SET revoked=? WHERE id=?", (int(time.time()), verifier(session_token)))
            audit(db, row["key_id"], "session.close", row["key_id"])


def finish(request_id, status, duration, counts):
    with connect(write=True) as db:
        db.execute("""UPDATE usage SET status=?,duration_ms=?,input_tokens=?,output_tokens=?
                      WHERE id=? AND status IS NULL""",
                   (status, duration, counts[0], counts[1], request_id))


# --- Command line (out-of-band administration) --------------------------------------------

def _scopes(value):
    return [item for item in value.replace(",", " ").split() if item]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.api.keys", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-client", help="Create a client and print its first key once")
    create.add_argument("--name", required=True)
    create.add_argument("--owner", required=True)
    create.add_argument("--kind", choices=KINDS, required=True)
    create.add_argument("--scopes", type=_scopes, help="Default: admin for admin clients")
    create.add_argument("--rpm", type=int, default=60)
    create.add_argument("--daily", type=int, default=2000)
    create.add_argument("--concurrency", type=int, default=1)
    create.add_argument("--days", type=int, default=90)
    sub.add_parser("list", help="Clients and keys (no secret)")
    key = sub.add_parser("issue-key", help="Issue a new key for a client (printed once)")
    key.add_argument("client")
    key.add_argument("--scopes", type=_scopes)
    key.add_argument("--days", type=int, default=90)
    revoke = sub.add_parser("revoke-key", help="Revoke a key and its sessions")
    revoke.add_argument("key_id")
    sub.add_parser("migrate", help="Apply the additive schema migrations")
    args = parser.parse_args(argv)
    actor = "cli:" + (os.getenv("USERNAME") or os.getenv("USER") or "local")
    try:
        if args.command == "migrate":
            with connect() as db:
                print(json.dumps({"schema_version": db.execute("PRAGMA user_version").fetchone()[0]}))
        elif args.command == "list":
            with connect() as db:
                clients = [dict(row) for row in db.execute(
                    "SELECT id,name,owner,kind,status,scopes,rpm,daily,concurrency FROM clients ORDER BY created")]
                for client in clients:
                    client["keys"] = [dict(row) for row in db.execute(
                        "SELECT id,scopes,expires,revoked,last_used FROM api_keys WHERE client_id=?", (client["id"],))]
            print(json.dumps(clients, indent=1))
        elif args.command == "create-client":
            scopes = args.scopes or (["admin"] if args.kind == "admin" else None)
            if not scopes:
                parser.error("--scopes is required for service and external clients")
            with connect(write=True) as db:
                client = create_client(db, actor, name=args.name, owner=args.owner, kind=args.kind, scopes=scopes,
                                       rpm=args.rpm, daily=args.daily, concurrency=args.concurrency)
                issued = issue(db, actor, client, scopes, args.days)
            print(json.dumps({"client_id": client} | issued, indent=1))
            print("The token above is shown once; store it in a secret manager.", file=sys.stderr)
        elif args.command == "issue-key":
            with connect(write=True) as db:
                row = db.execute("SELECT scopes FROM clients WHERE id=?", (args.client,)).fetchone()
                if not row:
                    parser.error("Unknown client")
                issued = issue(db, actor, args.client, args.scopes or row["scopes"].split(), args.days)
            print(json.dumps(issued, indent=1))
            print("The token above is shown once; store it in a secret manager.", file=sys.stderr)
        elif args.command == "revoke-key":
            with connect(write=True) as db:
                print(json.dumps({"revoked": revoke_key(db, actor, args.key_id)}))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
