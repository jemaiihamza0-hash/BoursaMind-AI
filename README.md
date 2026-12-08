# BoursaMind AI

Moteur d'intelligence financière local (BVMT / Tunisie) : consommation du corpus Collector Pro,
synchronisation incrémentale, extraction et analyse financière, ratios, comparaisons
banques/sociétés et sectorielles, RAG (embeddings Qwen via Ollama), réponses Qwen avec citations,
API FastAPI. Aucun scraping interne : la collecte relève exclusivement de Collector Pro.

## Structure

```
app/
  config.py            configuration centrale (chemins, surchargeables par variables d'env.)
  vector_store.py      point d'entrée unique ChromaDB (corrige la limite d'index HNSW sous Windows)
  ingestion/           collector_sync (watch/reconcile/search), pipeline documents, OCR, catalogue
  rag_backend/         API FastAPI, extraction/validation financière, client Ollama, retrieval
  rag/                 intégration RAG, retrieval hybride
  ai/                  analyse hybride, évaluation
  evidence/            garde-fou de preuves (citations)
  data/                construction des jeux d'entraînement
data/training/         jeux d'entraînement versionnés (zips V1–V3, snapshot RAG brut)
docs/missions/         rapports de mission ; docs/pending/ patchs différés ; docs/integrity/ manifestes
scripts/               run-local.ps1, start-collector-watch.ps1
storage/               bases et vecteurs (ignoré par git)
tests/                 suite pytest
```

## Environnement

Environnement officiel unique : `.venv` (Python 3.13).

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
```

Variables : voir `.env.example`. Ollama doit servir `qwen3-embedding:0.6b` et `qwen3.5:9b-q4_K_M`.

## Commandes

```powershell
# Watch Collector (clé demandée de façon masquée, un seul worker autorisé)
scripts\start-collector-watch.ps1

# Analyse locale
scripts\run-local.ps1 --help

# API
.venv\Scripts\python.exe -m uvicorn app.rag_backend.main:app --host 127.0.0.1 --port 8001
```
