# BoursaMind AI

Moteur d'intelligence financière (BVMT / Tunisie) au-dessus du corpus de Collector Pro :
synchronisation incrémentale (texte Collector d'abord), recherche documentaire, extraction des états
financiers, indicateurs, ratios, comparaisons et analyses sectorielles calculés en Decimal, réponses
citées (le moteur calcule, le modèle local explique), API sécurisée et console d'administration.
Aucun scraping : la collecte relève exclusivement de Collector Pro. Aucun service IA payant.

## Architecture (une seule)

```
app/
  config.py              configuration (.env + variables d'environnement), chemins, réseau, modèles
  llm.py                 client Ollama (génération bornée en concurrence, désactivable)
  issuers.py             registre des émetteurs (config/issuers.json), identité des documents
  services.py            services partagés par l'API (corpus, moteur financier, rapports)
  evaluation.py          banc d'évaluation des réponses (tests/fixtures/collector_qa_eval.json)
  ingestion/             collector_sync (worker unique), catalogue, découpage, OCR local de secours
  retrieval/             corpus Collector (recherche, réponses citées), magasin Chroma sous verrou
  engine/                états financiers (statements), base financière (store), réponses chiffrées
  api/                   FastAPI : /api/v1 (public), /admin, clés et quotas, sécurité
  control/               console /control (HTML/JS statiques, session admin)
config/                  concepts financiers, émetteurs, synchronisation Collector
scripts/                 démarrage worker / API / tunnel (PowerShell et sh)
docs/                    rapports de mission, contrat OpenAPI
storage/                 données (ignoré par git) : corpus/, databases/client_api.sqlite, lac
tests/                   suite pytest (dont schémas du contrat Platform v1)
```

## Installation

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt     # Windows : .venv\Scripts\python.exe
.venv/bin/python -m pytest -q
```

Configuration : copier `.env.example` vers `.env` (jamais versionné). Ollama doit servir
`qwen3-embedding:0.6b` (indispensable) et le modèle de génération (`OLLAMA_CHAT_MODEL`), ou
`BOURSAMIND_GENERATION=off` pour un mode extractif sans LLM. OCR de secours : Tesseract avec `fra` et
`eng` (`TESSDATA_PREFIX` ou `/usr/share/tesseract-ocr/*/tessdata`).

## Synchronisation Collector Pro

- Un seul worker écrit (`watch`) ; l'API lit le catalogue en lecture seule et le corpus sous verrou.
- Texte Collector d'abord : une version `pending`/`processing` est attendue (événement
  `document.extracted`) jusqu'à `BOURSAMIND_EXTRACTION_WAIT` ; l'original n'est téléchargé que pour
  l'OCR des seules pages illisibles ou en repli justifié (`source`, `fallback_reason` journalisés).
- File persistante : curseur d'événements durable, tentatives et quarantaines journalisées, reprise
  après arrêt ; demandes de retraitement déposées par `/admin` dans `<racine>/requests`.
- Après chaque passe qui publie, la base financière est reconstruite (au plus toutes les
  `BOURSAMIND_FINANCIALS_INTERVAL` s), l'ancienne étant conservée en `.previous.sqlite`.

## API

- `/api/v1` (clé `Authorization: Bearer bm9_…`, scopes et quotas par client) : `answer`, `search`,
  `documents`, `issuers`, `financials/*` (couverture, indicateurs, historique, états, recherche dans
  les lignes, comparaisons, incohérences), `sectors/{secteur}`, `reports/analyze`, `stats`, `status`,
  et le contrat Platform v1 `rag/query`, `financial/analyze`. Contrat : `docs/openapi.json`.
- `/admin` et `/control` : clé de type `admin`, session HttpOnly + jeton CSRF, réseau interne seulement.
- HTTP accepté seulement depuis `BOURSAMIND_INTERNAL_NETWORKS` ; ailleurs HTTPS (proxy TLS déclaré
  dans `BOURSAMIND_TRUSTED_PROXIES`).
- Moteur financier : un chiffre est `VERIFIED` quand les identités comptables tiennent exactement ;
  ratios et comparaisons n'utilisent que des chiffres `VERIFIED`, même date d'arrêté et même périmètre ;
  les désaccords entre documents sont signalés (`conflict` / `discrepancy`), jamais tranchés en silence.

## Commandes

```sh
# Clés : migration, client admin (clé affichée une seule fois), liste sans secret
python -m app.api.keys migrate
python -m app.api.keys create-client --name console --owner exploitation --kind admin
python -m app.api.keys list

# Worker (clé Collector demandée sans écho, jamais écrite)
scripts/start-collector-watch.sh          # Windows : scripts\start-collector-watch.ps1

# API (http://127.0.0.1:8001, console /control, Swagger /docs)
scripts/serve-api.sh

# Base financière (lecture du corpus, écrit <racine>/collector_financials.sqlite)
python -m app.engine.store build

# Évaluation des réponses
python -m app.evaluation --mode answer --out eval.json
```

Image Docker préparatoire : `Dockerfile`, `docker-compose.example.yml` (le déploiement relève de
missions ultérieures ; dans un conteneur, `COLLECTOR_URL` et `COLLECTOR_INTERNAL_HTTP=1` désignent
Collector sur le réseau privé).
