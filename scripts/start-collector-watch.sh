#!/usr/bin/env sh
# Linux equivalent of start-collector-watch.ps1: runs the single Collector Pro synchronization
# worker in the foreground (systemd, Docker), resuming from its durable checkpoint.
# The reader key comes from COLLECTOR_READER_API_KEY (systemd credential, Docker secret file via
# COLLECTOR_READER_API_KEY_FILE) or is asked without echo; it is never printed or written.
# SIGTERM stops the worker cleanly between documents.
set -eu
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON=python3
COLLECTOR="${COLLECTOR_URL:-http://127.0.0.1:18481}"
INTERVAL="${SYNC_INTERVAL:-60}"
BATCH="${SYNC_BATCH:-5}"

if pgrep -f "app.ingestion.collector_sync watch" >/dev/null 2>&1; then
    echo "Un watch est deja actif ; aucun second worker n'est lance." >&2
    exit 1
fi
if [ -z "${COLLECTOR_READER_API_KEY:-}" ] && [ -n "${COLLECTOR_READER_API_KEY_FILE:-}" ]; then
    COLLECTOR_READER_API_KEY="$(cat "$COLLECTOR_READER_API_KEY_FILE")"
fi
if [ -z "${COLLECTOR_READER_API_KEY:-}" ]; then
    [ -t 0 ] || { echo "COLLECTOR_READER_API_KEY absente." >&2; exit 1; }
    printf "Cle READER Collector (saisie masquee) : " >&2
    stty -echo; read -r COLLECTOR_READER_API_KEY; stty echo; echo >&2
fi
curl -fsS --max-time 10 "$COLLECTOR/health" >/dev/null || { echo "Collector injoignable sur $COLLECTOR." >&2; exit 1; }

export COLLECTOR_READER_API_KEY
export COLLECTOR_SYNC_AUTOMATIC=1
exec "$PYTHON" -m app.ingestion.collector_sync watch --interval "$INTERVAL" --batch-size "$BATCH" \
    --collector "$COLLECTOR"
