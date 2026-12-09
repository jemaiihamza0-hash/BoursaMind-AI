# BoursaMind AI — preparatory image (deployment itself: missions M09/M11).
# One image, two roles: the API (scripts/serve-api.sh) and the single synchronization worker
# (scripts/start-collector-watch.sh). Data, keys and models live outside the image:
#   /app/storage   volume (corpus, client_api.sqlite, lake) — never baked in
#   Ollama         separate service, reached through OLLAMA_BASE_URL / OLLAMA_EMBED_URL
FROM python:3.13-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra tesseract-ocr-eng curl procps \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app app
COPY config config
COPY scripts/*.sh scripts/
RUN chmod 0755 scripts/*.sh \
 && useradd --system --uid 10001 --home-dir /app boursamind \
 && mkdir -p /app/storage && chown boursamind /app/storage

USER boursamind
ENV PYTHONUNBUFFERED=1 PYTHON=python \
    BOURSAMIND_STORAGE_ROOT=/app/storage \
    API_HOST=0.0.0.0
VOLUME ["/app/storage"]
EXPOSE 8001
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fsS http://127.0.0.1:8001/health || exit 1
CMD ["scripts/serve-api.sh"]
