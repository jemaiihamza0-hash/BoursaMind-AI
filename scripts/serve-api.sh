#!/usr/bin/env sh
# Serves the BoursaMind AI API (FastAPI) in the foreground. Plain HTTP is only for the loopback or
# an authenticated private network (BOURSAMIND_INTERNAL_NETWORKS); public access goes through a
# TLS reverse proxy listed in BOURSAMIND_TRUSTED_PROXIES. Forwarded headers are interpreted by
# the application only (uvicorn's own proxy handling is disabled).
set -eu
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON=python3
"$PYTHON" -m app.api.keys migrate
exec "$PYTHON" -m uvicorn app.api.main:app --host "${API_HOST:-127.0.0.1}" --port "${API_PORT:-8001}" \
    --no-proxy-headers --timeout-graceful-shutdown 30
