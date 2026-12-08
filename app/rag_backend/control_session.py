"""Loopback browser sessions backed by the existing human-review policy."""
from collections import deque
from hashlib import sha256
import secrets
from threading import Lock
from time import monotonic

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .financial_review_auth import ReviewDenied, authenticate_bearer, authenticate_digest, load_http_policy

router = APIRouter(prefix="/admin/session")
COOKIE = "bm_control"
ORIGIN = "http://localhost:8001"
TTL = 1800
ROLES = {"administrator", "reviewer", "observer"}
sessions = {}
attempts = deque()
lock = Lock()


class Login(BaseModel):
    token: str = Field(min_length=43, max_length=512)


def require_write(request):
    if request.headers.get("origin") != ORIGIN or request.headers.get("x-control-csrf") != "1":
        raise HTTPException(403, "Invalid browser request origin")


def browser_identity(request, required):
    if request.headers.get("host") != "localhost:8001":
        raise ReviewDenied("Browser sessions require the configured loopback host")
    if request.method not in {"GET", "HEAD"}:
        require_write(request)
    with lock:
        item = sessions.get(request.cookies.get(COOKIE))
    if not item or item[1] <= monotonic():
        raise ReviewDenied("Sign in to the Control Center")
    policy = load_http_policy()
    return policy, authenticate_digest(policy, item[0], required)


@router.post("/login", status_code=204)
def login(body: Login, request: Request, response: Response):
    require_write(request)
    if request.headers.get("host") != "localhost:8001":
        raise HTTPException(403, "Use localhost:8001")
    now = monotonic()
    with lock:
        while attempts and attempts[0] < now - 60:
            attempts.popleft()
        if len(attempts) >= 20:
            raise HTTPException(429, "Too many sign-in attempts")
        attempts.append(now)
    try:
        authenticate_bearer(load_http_policy(), body.token, ROLES)
    except ReviewDenied as exc:
        raise HTTPException(401, "Invalid credential or review policy unavailable") from exc
    session = secrets.token_urlsafe(32)
    with lock:
        for key, (_, expiry) in list(sessions.items()):
            if expiry <= now:
                del sessions[key]
        if len(sessions) >= 256:
            raise HTTPException(503, "Session capacity reached")
        sessions.pop(request.cookies.get(COOKIE), None)
        sessions[session] = (sha256(body.token.encode()).hexdigest(), now + TTL)
    response.set_cookie(COOKIE, session, max_age=TTL, httponly=True, secure=True,
                        samesite="strict", path="/admin")


@router.get("")
def status(request: Request):
    try:
        _, principal = browser_identity(request, ROLES)
    except ReviewDenied as exc:
        raise HTTPException(401, "Sign in required") from exc
    return {"subject": principal.subject, "role": principal.role}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    require_write(request)
    with lock:
        sessions.pop(request.cookies.get(COOKIE), None)
    response.delete_cookie(COOKIE, path="/admin", secure=True, httponly=True, samesite="strict")
