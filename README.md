# BoursaMind AI

Moteur d'intelligence financière local (BVMT / Tunisie) : consommation du corpus Collector Pro,
synchronisation incrémentale, extraction et analyse financière, ratios, comparaisons
banques/sociétés et sectorielles, RAG (embeddings Qwen via Ollama), réponses Qwen avec citations,
API FastAPI. Aucun scraping interne : la collecte relève exclusivement de Collector Pro.

## Structure

```
app/
  config.py            configuration centrale (chemins, surchargeables par variables d'env.)
  vector_store.py      point d'entrée unique ChromaDB + verrou inter-processus des magasins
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

## Synchronisation Collector Pro

- Texte extrait par Collector Pro utilisé en priorité ; OCR local (Tesseract) seulement pour les
  pages sans texte exploitable, en parallèle borné (`BOURSAMIND_OCR_WORKERS`), avec cache persistant
  `<root>/ocr_cache` par empreinte de contenu et page.
- Une seule collection Chroma `collector-corpus` ; chaque chunk porte sa clé de contenu `content`.
- Les versions déjà publiées et les quarantaines déterministes (même pipeline) ne sont pas retraitées ;
  `collector_attempts` journalise chaque tentative (méthodes, durées, motif de quarantaine).
- Un seul worker écrit ; `status`, `search` et `answer` lisent le catalogue en lecture seule et le
  corpus sous verrou, avec une vue fraîche : ils restent utilisables pendant un import.

## Corpus Collector dans l'API (`/ai/collector`, Swagger : `/docs`)

- `status`, `stats`, `issuers`, `documents` (société / période), `search` (filtres émetteur et période,
  reclassement, déduplication), `answer`, `financials/coverage`, `financials/{code}` (indicateurs et
  ratios), `financials/{code}/history`, `financials/{code}/statements` (toutes les lignes imprimées),
  `financials/compare`, `financials/search` (recherche dans les lignes des états),
  `financials/inconsistencies`, `sectors/{secteur}`, `reports/analyze`.
- Émetteur d'un document = son identité (nom de fichier, titre, domaine), jamais une mention dans le
  texte : une banque citée comme contrepartie n'est pas une preuve la concernant. Registre :
  `config/issuers.json` ; un émetteur non enregistré garde le radical du nom de ses états financiers.
- `answer` : une question chiffrée (émetteur + indicateur, FR/AR/EN) est servie par le moteur
  financier (valeur imprimée, statut, document, page, ligne citée ; ratios, évolutions et classements
  calculés en Decimal) ; sinon Qwen local répond sur extraits et ne peut citer que des chiffres présents
  dans ses extraits. Sans extrait admissible : `insufficient_context`.
- Moteur financier multi-secteur : `python -m app.ingestion.collector_financials build` lit les états
  financiers et rapports annuels publiés (banques BCT, assurances, leasing, sociétés NCT ; français et
  arabe) et écrit `<root>/collector_financials.sqlite` (jamais `financial.db`) : observations, toutes
  les lignes imprimées (`line_items`), documents et contrôles. Concepts, synonymes FR/AR/EN, profils
  sectoriels et identités : `config/financial_concepts.json` (extensible sans code). Un chiffre est
  `VERIFIED` quand les identités comptables tiennent exactement ; les ratios n'utilisent que des
  chiffres `VERIFIED` ; les désaccords entre documents sont signalés (`conflict` / `discrepancy`).
  Comparaisons : même date d'arrêté, même périmètre (individuel / consolidé), en TND.
- Évaluation : `python -m app.rag_backend.collector_eval` (jeu `tests/fixtures/collector_qa_eval.json`).

## Commandes

```powershell
# Watch Collector (clé demandée de façon masquée, un seul worker autorisé)
scripts\start-collector-watch.ps1

# Recherche / réponse citée sur le corpus Collector (pendant ou hors import)
.venv\Scripts\python.exe -m app.ingestion.collector_sync answer --question "..." `
    --collector http://127.0.0.1:18481 --root .sync4-final-20261208 --config config\collector_sync.json

# Migration d'un ancien magasin (une collection par document) vers le corpus unique, worker arrêté
.venv\Scripts\python.exe -m app.ingestion.collector_sync consolidate --prune --collector ... --root ... --config ...

# Indicateurs bancaires dérivés du corpus (après une synchronisation)
.venv\Scripts\python.exe -m app.ingestion.collector_financials build

# Analyse locale
scripts\run-local.ps1 --help

# API
.venv\Scripts\python.exe -m uvicorn app.rag_backend.main:app --host 127.0.0.1 --port 8001
```
