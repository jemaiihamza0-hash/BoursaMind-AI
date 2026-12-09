"""Transport and access security of the API, applied to every request.

- Client address: the socket peer, or X-Forwarded-For when the peer is a trusted proxy.
- HTTPS: required for every client outside BOURSAMIND_INTERNAL_NETWORKS (loopback and the
  private Docker network may use HTTP). Behind a TLS proxy, X-Forwarded-Proto is honoured only
  from BOURSAMIND_TRUSTED_PROXIES.
- Admin routes and /control: internal networks only unless BOURSAMIND_ADMIN_INTERNAL_ONLY=0.
- Request bodies: bounded (Content-Length and streamed size).
- Abuse: repeated authentication failures from one address are throttled.
- Every response carries X-Request-ID and hardening headers; errors are JSON
  {"request_id", "error"}; one access-log line per request, never with credentials.

Authentication itself (API keys, admin sessions, quotas) lives in app.api.keys; the
dependencies below bind it to routes.
"""
from collections import defaultdict, deque
from ipaddress import ip_address, ip_network
from time import monotonic, perf_counter
import json
import logging
import secrets

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from app import llm
from app.api import keys
from app.config import (ADMIN_INTERNAL_ONLY, INTERNAL_NETWORKS, MAX_BODY_BYTES, SECURE_COOKIES,
                        TRUSTED_PROXIES)

ACCESS = logging.getLogger("boursamind.access")
SESSION_COOKIE = "bm_session"
INTERNAL = [ip_network(value, strict=False) for value in INTERNAL_NETWORKS]
PROXIES = [ip_network(value, strict=False) for value in TRUSTED_PROXIES]
ADMIN_PREFIXES = ("/admin", "/control")
PUBLIC_PATHS = {"/health"}


class Failures:
    """Sliding window of authentication failures per client address (in-process)."""

    def __init__(self, limit=20, window=300):
        self.limit, self.window = limit, window
        self.events: dict[str, deque] = defaultdict(deque)

    def _trim(self, address, now):
        events = self.events[address]
        while events and events[0] <= now - self.window:
            events.popleft()
        if not events:
            self.events.pop(address, None)
        return events

    def blocked(self, address):
        now = monotonic()
        events = self._trim(address, now)
        return len(events) >= self.limit and int(events[0] + self.window - now) + 1

    def record(self, address):
        now = monotonic()
        self._trim(address, now)
        self.events[address].append(now)
        if len(self.events) > 10000:  # bounded memory under address spraying
            self.events.pop(next(iter(self.events)))


failures = Failures()


def _in(address, networks):
    try:
        parsed = ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in networks)


def client_address(scope):
    peer = (scope.get("client") or ("", 0))[0]
    if PROXIES and _in(peer, PROXIES):
        forwarded = dict(scope["headers"]).get(b"x-forwarded-for", b"").decode("latin-1")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        while hops and _in(hops[-1], PROXIES):
            hops.pop()
        if hops:
            return hops[-1]
    return peer


def is_https(scope):
    if scope.get("scheme") == "https":
        return True
    peer = (scope.get("client") or ("", 0))[0]
    if PROXIES and _in(peer, PROXIES):
        proto = dict(scope["headers"]).get(b"x-forwarded-proto", b"").decode("latin-1")
        return proto.split(",")[0].strip().lower() == "https"
    return False


def error_body(request_id, status, message, extra=None):
    return json.dumps({"request_id": request_id, "error": message} | (extra or {})).encode()


class Guard:
    """Pure ASGI middleware (streams are not buffered by it)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = perf_counter()
        request_id = secrets.token_hex(16)
        address = client_address(scope)
        internal = _in(address, INTERNAL)
        path = scope.get("path", "")
        state = scope.setdefault("state", {})
        state.update(request_id=request_id, address=address, internal=internal, usage=None, tokens=[])
        status_holder = {"status": 500}

        async def reply(status, message, headers=()):
            body = error_body(state["request_id"], status, message)
            await send_wrapper({"type": "http.response.start", "status": status, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                *headers]})
            await send_wrapper({"type": "http.response.body", "body": body})

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                usage = state.get("usage")
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                headers.append((b"x-request-id", ((usage or {}).get("request_id") or state["request_id"]).encode()))
                headers += [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                            (b"x-frame-options", b"DENY")]
                if path.startswith("/control"):
                    headers.append((b"content-security-policy",
                                    b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"))
                    headers.append((b"cache-control", b"no-cache"))  # revalidated: a new version shows at once
                elif not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
                if is_https(scope):
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
                message = dict(message, headers=headers)
            await send(message)

        try:
            if not internal and not is_https(scope) and path not in PUBLIC_PATHS:
                return await reply(403, "HTTPS is required outside the internal network")
            if ADMIN_INTERNAL_ONLY and not internal and path.startswith(ADMIN_PREFIXES):
                return await reply(404, "Not found")
            retry = failures.blocked(address)
            if retry:
                return await reply(429, "Too many authentication failures", [(b"retry-after", str(retry).encode())])
            length = dict(scope["headers"]).get(b"content-length")
            if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
                return await reply(413, "Request body too large")
            received = 0

            async def bounded_receive():
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > MAX_BODY_BYTES:
                        raise BodyTooLarge()
                return message

            try:
                await self.app(scope, bounded_receive, send_wrapper)
            except BodyTooLarge:
                await reply(413, "Request body too large")
        finally:
            duration = round((perf_counter() - started) * 1000)
            usage = state.get("usage")
            status = status_holder["status"]
            if status == 401:
                failures.record(address)
            if usage:
                counts = (state["tokens"] + [None, None])[:2]
                try:
                    await run_in_threadpool(keys.finish, usage["request_id"], status, duration, counts)
                except Exception:  # accounting must not hide the response already sent
                    ACCESS.exception("usage accounting failed for %s", usage["request_id"])
            ACCESS.info(json.dumps({
                "request_id": (usage or {}).get("request_id") or state["request_id"], "address": address,
                "method": scope.get("method"), "path": path, "status": status, "duration_ms": duration,
                "client": (usage or {}).get("client_id"), "key": (usage or {}).get("key_id")}))


class BodyTooLarge(Exception):
    pass


# --- Route dependencies -------------------------------------------------------------------

def _bearer(request: Request):
    raw = request.headers.get("authorization", "")
    scheme, _, credential = raw.partition(" ")
    if scheme.lower() != "bearer" or not credential or len(raw) > 160:
        if not raw and "x-api-key" in request.headers:
            raise keys.Denied(401, "Use Authorization: Bearer instead of X-API-Key")
        return None
    return credential.strip()


def _bind(request: Request, principal):
    request.state.usage = principal
    request.state.tokens.clear()
    llm.usage_sink.set(request.state.tokens)
    return principal


def require(scope: str, *, model: bool = False):
    """Dependency: an API key holding `scope`; quota admission; usage recorded."""

    async def dependency(request: Request):
        token = _bearer(request)
        if token is None:
            raise keys.Denied(401, "Client API key required")
        endpoint = request.scope.get("route").path if request.scope.get("route") else request.url.path
        principal = await run_in_threadpool(keys.admit, token, scope, endpoint.lstrip("/"),
                                            llm.MODEL if model else None)
        return _bind(request, principal)

    return dependency


async def require_admin(request: Request):
    """Dependency for /admin: an admin API key (automation) or a /control session cookie.
    Session-authenticated mutations must carry the session's CSRF token."""
    endpoint = (request.scope.get("route").path if request.scope.get("route") else request.url.path).lstrip("/")
    token = _bearer(request)
    if token is not None:
        principal = await run_in_threadpool(keys.admit, token, "admin", endpoint)
    else:
        cookie = request.cookies.get(SESSION_COOKIE)
        if not cookie:
            raise keys.Denied(401, "Admin session required")
        csrf = None
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            csrf = request.headers.get("x-csrf-token") or "-"
        principal = await run_in_threadpool(keys.admit_session, cookie, endpoint, csrf)
    if principal["kind"] != "admin":
        raise keys.Denied(403, "Admin role required")
    return _bind(request, principal)


def session_cookie(response, value, expires):
    response.set_cookie(SESSION_COOKIE, value, max_age=max(0, expires), httponly=True,
                        secure=SECURE_COOKIES, samesite="strict", path="/")
