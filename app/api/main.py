"""BoursaMind AI API: one application, one engine.

    uvicorn app.api.main:app --host 127.0.0.1 --port 8001

/api/v1  public contract (API keys, scopes, quotas)        app.api.public
/admin   administration (admin key or /control session)   app.api.admin
/control administration console (static, same origin)     app/control
/health  liveness (no authentication, no detail)
"""
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app.api import admin, keys, public
from app.api.security import Guard
from app.config import CORS_ORIGINS

LOGGER = logging.getLogger("boursamind.api")
CONTROL = Path(__file__).resolve().parents[1] / "control"
VERSION = "1.0.0"


def failure(request: Request, status: int, message: str, headers=None, extra=None):
    usage = getattr(request.state, "usage", None)
    body = {"request_id": (usage or {}).get("request_id") or request.state.request_id, "error": message}
    if request.url.path.startswith("/api/v1/"):
        body["quota_consumed"] = bool(usage)
    return JSONResponse(body | (extra or {}), status_code=status, headers=headers)


def contract(app: FastAPI):
    """The OpenAPI document with its credentials: an API key (Bearer) on /api/v1; on /admin an
    admin key, or the /control session cookie with its X-CSRF-Token header on changes."""
    if app.openapi_schema:
        return app.openapi_schema
    spec = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    spec.setdefault("components", {})["securitySchemes"] = {
        "apiKey": {"type": "http", "scheme": "bearer", "bearerFormat": "bm9_<id>.<secret>"},
        "adminSession": {"type": "apiKey", "in": "cookie", "name": "bm_session"}}
    for path, operations in spec["paths"].items():
        for operation in operations.values():
            operation["security"] = ([{"apiKey": []}, {"adminSession": []}] if path.startswith("/admin")
                                     else [{"apiKey": []}])
    app.openapi_schema = spec
    return spec


def create_app() -> FastAPI:
    app = FastAPI(title="BoursaMind AI", version=VERSION,
                  description="Financial intelligence over the Collector Pro corpus: computed figures with "
                              "their printed source, cited documentary answers, sector analyses.")

    @app.exception_handler(keys.Denied)
    async def denied(request: Request, exc: keys.Denied):
        if exc.request_id:
            request.state.request_id = exc.request_id
        headers = {}
        if exc.retry:
            headers["Retry-After"] = str(exc.retry)
        if exc.status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return failure(request, exc.status, exc.message, headers)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return failure(request, exc.status_code, message, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        details = [{"location": [str(part) for part in error.get("loc", ())], "message": error.get("msg")}
                   for error in exc.errors()[:20]]
        return failure(request, 422, "Invalid request", extra={"detail": details})

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        LOGGER.exception("Request %s failed", request.state.request_id)
        return failure(request, 500, "Request could not be completed")

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok"}

    app.include_router(public.router)
    app.include_router(admin.router)
    app.mount("/control", StaticFiles(directory=CONTROL, html=True), name="control")
    if CORS_ORIGINS:
        app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
                           allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"],
                           expose_headers=["X-Request-ID", "Retry-After"], max_age=600)
    app.add_middleware(Guard)
    app.openapi = lambda: contract(app)
    return app


app = create_app()
