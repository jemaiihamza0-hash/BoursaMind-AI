# MISSION M02 — BOURSAMIND AI CODE CLEANUP & CONSOLIDATION

Date : 2026-12-09 · Baseline git : `4e4a936` · Commit M02 : `3f4f859` (local, aucun push)
Verdict : **PARTIAL** (tout le périmètre compatible avec l'import actif est fait ; la bascule des modules gelés est différée à l'arrêt propre du worker).

## 1. Architecture avant / après

| Aspect | Avant | Après |
|---|---|---|
| Code applicatif | `app/` + `src/boursamind_ai/` (5 modules divergents, mojibake cp1252 dans les copies `app/`) | `app/` seul, encodage UTF-8 réparé, src supprimé |
| Accès ChromaDB | `chromadb.PersistentClient` ouvert à 5 endroits, sans protection | `app/vector_store.open_persistent_client` (point unique), 4 sites basculés, 1 gelé (collector_sync) |
| Embeddings | `MODEL`/`embed_texts` dupliqués (chroma_ingest ignorait `OLLAMA_BASE_URL`) | source unique `app.ingestion.collector_sync` + `ollama_client.BASE` |
| URL Ollama | codées en dur dans 4 modules / CLI | `OLLAMA_BASE_URL` partout |
| Données d'entraînement | dans `app/data/training`, `app/data/raw`, zips à la racine | `data/training/` (+ `raw-rag-snapshot/`) |
| Rapports | 8 `MISSION-*.md` à la racine | `docs/missions/`, manifeste d'intégrité dans `docs/integrity/` |
| Environnements | 4 (`.venv` py3.15 cassé, `.venv313`, `.sync4-venv312`, `.mission104…/venv`) + Python autonome externe | `.venv` officiel (Python 3.13.17) ; worker encore sur l'ancien venv (voir §9) |
| Dépendances | requirements incomplet (bs4, xlrd manquants), non épinglé | `requirements.txt` épinglé (10 paquets) + `requirements-dev.txt` (pytest) ; `pip check` OK |
| Traces | ~74 dossiers/fichiers de traces à la racine | 48 archivés, 26 verrouillés par ACL (voir §10) |

## 2. Fichiers supprimés (récupérables depuis `4e4a936` et `D:\BoursaMind-backups\M02-20261209\code-before-m02.tar.gz`)

- `src/boursamind_ai/` : `__init__`, `build_dataset`, `evaluate`, `evidence_guard`, `rag_integration` (fusionnés dans `app/`).
- Modules morts sans aucun appelant : `app/rag_backend/ml_backtest.py`, `ml_explanation.py`, `ml_foundation.py`, `ml_registry.py`, `ml_research.py`, `financial_instruction_data.py`, `lake_backfill.py`.
- `request.json` (artefact temporaire, archivé), dossiers vides `app/admin`, `app/api`, `app/financial`, `app/report`.

## 3. Fichiers modifiés

- `app/ai/evaluate.py`, `app/evidence/evidence_guard.py`, `app/data/build_dataset.py` : version réparée (UTF-8 correct, sans BOM, LF), chemins vers `data/training`.
- `app/ingestion/chroma_ingest.py`, `tracked_ingest.py`, `app/rag/hybrid_retrieval.py` : `open_persistent_client`, embed/MODEL dédoublonnés.
- `app/ai/hybrid_analysis.py`, `app/rag/rag_integration.py` : modèle/URL depuis `ollama_client` / `OLLAMA_BASE_URL`.
- `app/ingestion/ingestion_admin_api.py`, `app/rag_backend/client_gateway.py` : erreurs inattendues journalisées (`LOGGER.exception`) au lieu d'être avalées ; `os.path.isreserved` à la place de `is_reserved` déprécié.
- `pyproject.toml`, `requirements*.txt`, `.gitignore`, `.gitattributes`, `scripts/start-collector-watch.ps1` (venv officiel au prochain démarrage).
- Ajouts : `app/vector_store.py`, `.env.example`, `README.md`, `docs/pending/M02-deferred-collector-sync.patch`.

## 4. Modules fusionnés

`src/boursamind_ai/{build_dataset,evaluate,evidence_guard,rag_integration}` → `app/data/build_dataset`, `app/ai/evaluate`, `app/evidence/evidence_guard`, `app/rag/rag_integration`. La version `src` (encodage correct) a servi de référence ; seules les importations `app.*` diffèrent. Preuve : le jeu V2 se reconstruit à l'identique octet par octet avec le code réparé, alors que l'ancien code refusait (« Frozen V2 test would change »).

Conservés après examen (fonctionnalité réelle) : `hybrid_analysis`/`hybrid_retrieval`, `ingest.py` (reconstruction index historique), `review_cli`/`review_bootstrap` (vérification humaine des chiffres, pas de validation de sources), `collector_market_adapter`, `lake_feed`.

## 5. Dépendances

Retirées de l'environnement officiel : tout ce qui n'est pas importé par `app/` (l'ancien `.venv` py3.15 cassé est archivé). Ajoutées car réellement importées mais absentes : `beautifulsoup4`, `xlrd`. Listes `pip freeze` de chaque ancien env : `D:\BoursaMind-backups\M02-20261209\envs\`.

## 6. Environnement officiel

`.venv` — Python 3.13.17, `pip install -r requirements-dev.txt`, `pip check` OK. Commandes : voir `README.md`.

## 7. Structure finale

```
app/{config.py, vector_store.py, ingestion/, rag_backend/, rag/, ai/, evidence/, data/}
data/training/   docs/{missions,pending,integrity}/   scripts/   tests/   storage/ (ignoré)
```

## 8. Bugs corrigés

1. **Erreur ChromaDB intermittente** « Error creating hnsw segment reader: Nothing found on disk » — cause racine : Chroma dimensionne son cache d'index HNSW à `msvcrt._getmaxstdio() // 5` = 102 sous Windows ; au-delà de 102 collections (une par document Collector), les index évincés échouent. Correctif : `_setmaxstdio(2048)` (max msvcrt) → 409 index, dans `app/vector_store.py`. Test `tests/test_vector_store.py` : 74 erreurs sans correctif, 0 avec. Reproduit sur une copie des vecteurs de production : `collector_sync search` échoue aujourd'hui, réussit (5 résultats) avec le correctif. **Aucune reconstruction ChromaDB** : elle n'est pas nécessaire.
2. Mojibake arabe/français dans 3 modules `app/` (unités arabes non reconnues, prompts corrompus).
3. `build_dataset` V2 cassé (chemin de données invalide).
4. `chroma_ingest` ignorait `OLLAMA_BASE_URL`.
5. Exceptions avalées silencieusement (503/500 sans trace).
6. `Path.is_reserved` déprécié (Python 3.13).
7. Dépendances manquantes (bs4, xlrd).

Vérifié : aucun appel sortant hors Ollama, API RAG locale et Collector (pas de scraping interne).

## 9. Reporté pour protéger le worker (à appliquer après arrêt propre)

Le worker (PID 43508, ancien venv `.mission104-real-20261207`) charge `collector_sync` et ses dépendances ; ils n'ont pas été modifiés à chaud.

- `docs/pending/M02-deferred-collector-sync.patch` (vérifié par `git apply --check`) : `collector_sync.main` → `open_persistent_client` ; suppression du BOM de `app/config.py`.
- Procédure : laisser terminer le reconcile → arrêt propre → `git apply docs/pending/M02-deferred-collector-sync.patch` → `pytest` → relancer via `scripts/start-collector-watch.ps1` (utilise désormais `.venv`) → archiver `.mission104-real-20261207/venv` et le Python autonome de `workspace\BoursaMind-RAG\.mission13-python`.
- D'ici là, `collector_sync search` en CLI reste exposé au bug Chroma (contournement : lancer via `raise_windows_index_cache_limit()` puis `runpy`).

## 10. Tests et validation

- `pytest` (.venv) : **158 passed, 3 skipped** (opt-in modèles Ollama live), 2 subtests passed, 25,6 s.
- Imports : 70 modules `app.*` importés, 0 erreur.
- API : `GET /health` → 200, `ollama_reachable: true`, modèle `qwen3.5:9b-q4_K_M`.
- Intégrité : empreintes historiques **14/14** identiques au manifeste du 2026-12-07 ; `financial.db` `integrity_check` ok ; catalogue d'ingestion `quick_check` ok (lecture seule).
- Import en cours (lecture seule, 2026-12-09 ~00:18) : reconcile 800/2440, 757 publiés, 23 en quarantaine (19 extraction_failed, 3 insufficient_text, 1 ocr_timeout), 0 retry, worker unique et actif.

## 11. Blocages restants

1. 26 dossiers de traces verrouillés par des ACL héritées du sandbox Codex (même `icacls` refusé). Ils sont ignorés par git. Pour les supprimer il faut une action administrateur (`takeown /f <dir> /r /d o` + `icacls /grant`), avec l'accord de l'utilisateur.
2. Bascule des modules gelés et retrait des anciens environnements : après l'arrêt du worker (§9).
3. Points structurels pour M03 :
   - collection Chroma unique : aujourd'hui une recherche interroge N collections, ce qui limite la correction à 409 index ;
   - accès Chroma multi-processus ;
   - trois magasins de retrieval ;
   - exposer le corpus Collector dans l'API ;
   - doublon du chemin d'upload face à Collector.

## 12. Pistes OCR pour M03

L'OCR représente environ 46 % du temps d'import (Tesseract local sur les PDF `ocr_review`). Pistes :
- OCR des pages en parallèle (pool de processus) ;
- réutiliser le texte OCR déjà produit par Collector Pro ;
- cache par empreinte de page ;
- timeouts par page adaptés ;
- évaluer un OCR GPU.

## Verdict : PARTIAL

Le nettoyage, la consolidation et la correction du bug Chroma sont faits, testés et commités en local. Le verdict n'est pas PASS pour deux raisons :
- la bascule du worker vers le code et l'environnement unifiés attend un arrêt propre ;
- 26 dossiers verrouillés nécessitent une action administrateur.

M03 n'est pas démarrée.
