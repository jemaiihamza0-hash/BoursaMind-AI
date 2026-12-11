# ECOSYSTEM — MISSION 01 : audit complet des trois projets locaux

Date : 2026-12-09. Audit en lecture seule. Aucun code modifié, rien supprimé, aucun push ni déploiement, VPS non touché, aucun service arrêté, worker de synchronisation non interrompu. Seule écriture : ce rapport. Les secrets ne sont jamais affichés, seulement les noms de variables.

Méthode :
- lecture du code, de l'état git et des conteneurs ;
- `diff -rq` entre les copies ;
- sondes HTTP en lecture (`/health`) ;
- tests exécutés sans effet de bord :
  - Collector Pro : conteneur jetable, dépôt monté en lecture seule ;
  - BoursaMind AI : `pytest` sur un répertoire temporaire.

Les informations non vérifiées sont marquées « à vérifier ».

## 1. Versions locales officielles

| Projet | Version candidate officielle | Branche / dernier commit | État git | Remote |
|---|---|---|---|---|
| **Collector Pro** | `C:\Users\LENOVO\Desktop\workspace\Collector-Pro` | `codex/m03-extraction-quality` / `a4ff8dc` (2026-12-09, OCR) | propre ; `a4ff8dc` local, sans upstream ; `origin/main` = `cc3177a` | `github.com/jemaiihamza0-hash/Collector-Pro` |
| **BoursaMind AI** | `C:\Users\LENOVO\Desktop\boursamindAI` | `main` / `b97862e` (2026-12-09) | propre, 140 fichiers suivis | **aucun remote** (dépôt GitHub à créer ou à choisir) |
| **BoursaMind Platform** | `C:\Users\LENOVO\Desktop\workspace\BoursaMind\BoursaMind` (sous-dossier du dépôt `workspace\BoursaMind`) | `main` / `e427e75` (2026-12-02, « Clean Stable Baseline ») | 1 commit d'avance sur `origin/main` (non poussé) ; 3 fichiers modifiés et 6 éléments non suivis (client BoursaMind AI, tests, `to_send.rar`) | `github.com/jemaiihamza0-hash/BoursaMind` |

Copies écartées :

| Dossier | Nature | Décision |
|---|---|---|
| `D:\BoursaMind` (dépôt `BoursaMind.git`, branche `codex/new-pc-recovery-20261117`, `88dec90` du 2026-11-20, 55 fichiers modifiés) | Ancien monodépôt de récupération : sous-dossiers `BoursaMind` (Platform), `BoursaMind-RAG`, `collector_pro` | Ancien. Contient des `.env` réels (contenu non lu) et la seule suite de tests Platform. |
| `D:\BoursaMind\collector_pro` | Lignée de production de Collector (code = commit `81e3e48`, `origin/codex/production-source-20261119`) : OCR limité à 20 pages, statut `ocr_review`, `compose.production.yaml` | Ancien. Éléments à porter : §12. |
| `D:\BoursaMind\BoursaMind-RAG` | **Ancien service RAG** (Alembic, Dockerfile, routes `/v1/*`, en-tête `X-BoursaMind-RAG-Key`), celui que l'ancien client de Platform appelle (déployé sur le VPS, port 8002, d'après l'audit de reprise) | À ne pas confondre avec BoursaMind AI. Remplacé par BoursaMind AI. |
| `C:\Users\LENOVO\Desktop\workspace\BoursaMind-RAG` (non git, fichiers jusqu'au 2026-12-03) | Prédécesseur direct de `boursamindAI` (copie de travail avant reprise) | Ancien. |
| `D:\test\BoursaMind` | Copie de Platform du 2026-11-20 | Doublon ancien. |
| `D:\new-pc-private-20261117\*` | Dossiers privés sans code source | Hors périmètre. |

Preuve pour Platform : la pile Docker locale qui tourne (`boursamind-local` : frontend, backend, worker, beat, postgres, redis, en bonne santé depuis 17 h) est construite depuis `workspace\BoursaMind\BoursaMind\docker-compose.yml`. Elle monte `backend/app` en direct, donc les modifications non commitées y sont actives.

## 2. Architecture de chaque projet

### Collector Pro (collecte, extraction, OCR, stockage, API)

- **Processus** : 3 processus (`api`, `worker`, `extractor`) sur une seule image, plus `db` (PostgreSQL 17) et `init-db`.
  - `app/api.py` : FastAPI et interface statique.
  - `app/worker.py` : planification toutes les 60 s ; un sous-processus `app.crawl` par job.
  - `app/spider.py` : Scrapy et scrapy-playwright, anti-SSRF, robots.txt, ETag, `Retry-After`.
  - `app/adapters` : adaptateurs CMF et BVMT.
  - `app/extract.py` : boucle d'extraction (pypdf, DOCX, HTML, XLSX, OCR Tesseract `ara+fra+eng` avec budget) ; CLI `--requeue`.
  - `app/bvmt_history.py` : CLI autonome, non branchée sur la file.
- **Stockage** :
  - tables `sources`, `source_settings`, `jobs`, `scheduled_collections`, `tasks`, `documents`, `versions`, `sync_clock`, `changes` ;
  - fichiers `blobs/<sha256>` (immuables), `sources/<id>/…` (liens physiques), `text/<version>.json`.
  - Pas d'Alembic : `create_all`.
- **API lecteur** (clé `READER_API_KEY`, en-tête `X-API-Key`) :
  - `GET /api/documents` (offset et limit 1-200) ;
  - `GET /api/documents/{id}` ;
  - `/versions` ;
  - `/file?version_id=` ;
  - `/text?version_id=` (pages et moteur) ;
  - `GET /api/changes?cursor&limit` (curseur monotone, `next_cursor`).
- **API admin** (clé `API_KEY` ou cookie) : sources, jobs, export, overview, et `POST /api/chat`, qui appelle **un LLM externe NVIDIA**.

### BoursaMind AI (intelligence financière, RAG, Qwen)

- **Application** : FastAPI `app/rag_backend/main.py`, exécutée localement en `.venv`, avec Ollama local (`qwen3-embedding:0.6b` 639 Mo, `qwen3.5:9b-q4_K_M` 6,6 Go).
- **Ingestion** : `app/ingestion/collector_sync.py`, un worker unique qui consomme l'API lecteur de Collector et écrit :
  - le catalogue SQLite en WAL ;
  - la collection ChromaDB `collector-corpus` (94 504 chunks) ;
  - l'OCR local pour les documents sans texte.
- **Intelligence financière** :
  - `financial_statements.py` : profils banque, assurance, leasing, société ; FR et AR ;
  - `collector_financials.py` : base dérivée `collector_financials.sqlite` ;
  - `financial_answers.py` : réponses calculées ;
  - `collector_eval.py` : évaluation.
- **API** :
  - `/ai/collector/*` : 15 routes M03 ;
  - `/ai/financial*` et `/ai/*` : moteur historique `financial.db` ;
  - `/api/v1/rag/query` et `/api/v1/financial/analyze` : passerelle client par jeton Bearer et scopes ;
  - routes d'administration et de contrôle.
- **Ce qui manque** :
  - **aucun Dockerfile ni compose** ;
  - des parties Windows (PowerShell, `taskkill`, `SetThreadExecutionState`) ; voir §4 et §6.

Détail de l'audit de code : voir l'annexe A.

### BoursaMind Platform (interface, marché, portefeuille, abonnements, administration)

- **Backend** : FastAPI async (SQLAlchemy et asyncpg), PostgreSQL 16 avec pgvector, 53 modèles, Alembic jusqu'à `0087`.
  - Redis : broker Celery, limitation de débit, quotas IA.
  - Celery worker et Beat ; Beat est vide par défaut (`BEAT_CORE_SCHEDULE_ENABLED=false`) et un scheduler in-process gère les alertes.
- **Frontend** : React 19, Vite 8, TypeScript, Tailwind 4, nginx non-root.
- **Domaines** (`/api/v1`) :
  - auth : JWT HS256, refresh en cookie HttpOnly, CSRF, royaumes user et admin ;
  - abonnements : demande puis validation admin, **sans paiement** ;
  - administration ;
  - portefeuille (11 routes) et paper trading (9) ;
  - marché, graphiques, stratégies, sociétés, BVMT ;
  - chat, RAG, recherche, rapports ;
  - alertes, support.
- **Moteur RAG embarqué** monté sur `/v1` (`api/engine/*`, environ 9 500 lignes).
- **Rôles** : INVESTOR, INTERMEDIARY, ANALYST, ADMIN. **Pas de MFA** : `ADMIN_MFA_DESIGN.md` est seulement une conception.

## 3. Inventaire technique

| | Collector Pro | BoursaMind AI | Platform |
|---|---|---|---|
| Langage / framework | Python 3.12, FastAPI, Scrapy, Playwright | Python 3.13 (.venv), FastAPI, ChromaDB, Ollama | Python 3.12 FastAPI ; React 19 / Vite |
| Base | PostgreSQL 17 (SQLite en local) | SQLite (catalogue, `financial.db`, base dérivée), ChromaDB | PostgreSQL 16 + pgvector, Redis 7 |
| Docker | Dockerfile, `compose.yaml` (db, init-db, api, worker, extractor), CI GitHub | **aucun** | 2 Dockerfiles, compose dev, prod, smoke ; systemd et nginx (aaPanel) |
| Tests | 35 tests, **35 réussis** aujourd'hui (conteneur jetable) | 200 réussis, 3 ignorés (aujourd'hui) | **0 test suivi par git** ; 22 tests non suivis (client IA) ; la suite complète (environ 140 fichiers et Vitest) n'existe que dans `D:` |
| Santé locale | image `collector-pro-local:m03` ; production via tunnel `127.0.0.1:18481/health` → `{"ok":true}` | `127.0.0.1:8765/health` → ok, Ollama joignable | backend `/api/v1/health` → 200 ; frontend `:3000` → 200 ; `/docs` désactivé |

Variables d'environnement (noms seulement) :

- **Collector Pro** : `DATABASE_URL`, `STORAGE_DIR`, `API_KEY`, `READER_API_KEY`, `BVMT_SCHEDULE_SOURCE_ID`, `BVMT_SCHEDULE_TIME`, `MAX_FILE_BYTES`, `LEASE_SECONDS`, `CRAWL_DELAY`, `CRAWL_CONCURRENCY`, `EXTRACTOR`, `OCR_ENABLED`, `OCR_LANGUAGES`, `OCR_BUDGET`, `COOKIE_SECURE`, `POSTGRES_PASSWORD`, `INSTALL_DOCLING`, `NVIDIA_API_KEY`, `PUBLIC_ORIGIN` (documentée mais lue nulle part), `TEST_DATABASE_URL`.
- **BoursaMind AI** : voir l'annexe A ; principalement `COLLECTOR_READER_API_KEY` (masquée), `BOURSAMIND_*` (délais, OCR, lots, priorité) et `BOURSAMIND_CLIENT_RAG_SHA256`.
- **Platform** : voir le §2 de l'annexe B.
  - Familles : `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `SECRETS_MASTER_KEY`, `CORS_ORIGINS`, `TRUSTED_*`, `SMTP_*`, `DEFAULT_ADMIN_*`, `OPENAI_*`, `ASSISTANT_*`, `SENTIMENT_*`, `BOURSAMIND_RAG_*`, `COLLECTOR_PRO_*`, `REPORT_ARTIFACT_S3_*`, `WEATHER_*`.
  - Nouvelles et non commitées : `BOURSAMIND_AI_*` (12 variables).

## 4. État fonctionnel des modules

| Module | État | Preuve |
|---|---|---|
| Collector : collecte, extraction, API lecteur | Fonctionnel en production (ancienne lignée) ; candidat testé (35/35) | tunnel `/health` ok ; flux `/api/changes` consommé (curseur 44 777) |
| Collector : OCR arabe / scans | Fonctionnel en local, **non déployé** | tests OCR réels dans le conteneur ; production : 82 `needs_ocr`, 42 `ocr_review` |
| Collector : chat NVIDIA | Prototype hors périmètre | `api.py:230-379` |
| AI : synchronisation Collector | Fonctionnelle (SYNC.4 PASS) | 2 455 publiés, 0 échec, réconciliation terminée |
| AI : moteur financier multi-secteur, `/ai/collector/*` | Fonctionnel (M03 PASS) | 3 308 VERIFIED ; évaluation 36/38 |
| AI : passerelle `/api/v1/rag/query` | **Déconnectée du nouveau moteur** : passe par `main.grounded_answer` (ancien `financial.db`), renvoie `unavailable` sans la liste blanche `BOURSAMIND_CLIENT_RAG_SHA256` | `client_gateway.py:116-127` |
| Platform : comptes, abonnements, portefeuille, paper trading, administration | En service localement (pile saine) ; aucun test dans la version candidate | conteneurs « healthy » |
| Platform : client BoursaMind AI (nouveau) | **Inactif** : variables `BOURSAMIND_AI_*` absentes du conteneur et des compose ; non commité | `docker inspect` : seules les variables `BOURSAMIND_RAG_*` sont présentes |
| Platform : client RAG historique | Pointe vers l'ancien service `BoursaMind-RAG` (`/v1/*`), pas vers BoursaMind AI | `services/boursamind_rag_client.py` ; routes `/v1/*` dans `D:\BoursaMind\BoursaMind-RAG\app\api\v1.py` |
| Platform : synchronisation Collector | Code présent (`data_sync.py`) ; `COLLECTOR_PRO_URL` vide dans le conteneur local | `docker inspect` |

## 5. Forces et faiblesses

**Forces**

- **Collector** :
  - anti-SSRF, `robots.txt`, curseur de changements monotone ;
  - stockage par contenu (sha256) avec écriture atomique, protection contre la traversée de chemin ;
  - API lecteur stable, identique entre les deux lignées (même schéma, mêmes routes) ;
  - CI.
- **AI** :
  - ingestion idempotente et reprise testée ;
  - moteur financier vérifié par identités comptables ; FR, AR, EN ; aucune valeur inventée ;
  - 200 tests.
- **Platform** :
  - périmètre fonctionnel riche, sécurité web soignée (CSRF, cookies, en-têtes, contrôle de configuration en production) ;
  - compose de production durci (read-only, `cap_drop`, réseaux séparés) ;
  - client IA strict (taille, timeouts, JSON exact).

**Faiblesses**

- **Responsabilités dupliquées** (§7) :
  - Platform garde une IA embarquée (OpenAI, Ollama, pgvector, moteur `/v1`), une extraction et un OCR, et un parsing d'états financiers ;
  - Collector garde un chat LLM.
- **Contrats non alignés** (§9) : Platform parle à l'ancien RAG ; le nouveau client vise une passerelle IA branchée sur l'ancien moteur.
- **BoursaMind AI** n'est pas conteneurisé, comporte du code propre à Windows et n'a pas de remote GitHub.
- **Platform** : version candidate sans tests ni CI ; travail non commité ; documentation inexacte (`PROJECT_ARCHITECTURE.md` cite des tests et une CI absents).
- **Divergences de lignées** :
  - Collector : production `81e3e48` contre candidat `a4ff8dc` ;
  - Platform : `D:` contient des tests absents du candidat.

## 6. Bugs détectés

Démontrés par le code (fichier:ligne). « À vérifier » signale une hypothèse non prouvée.

**Collector Pro**

1. `scheduler.py:18` : `ZoneInfo("Africa/Tunis")` alors que `tzdata` a été retiré des dépendances. Erreur sous Windows dès que `BVMT_SCHEDULE_SOURCE_ID` est défini. L'image Docker est probablement épargnée (à vérifier).
2. `PUBLIC_ORIGIN` n'est jamais lu. Le contrôle d'origine (`api.py:66-70`) compare `Origin` à `request.base_url` ; derrière un proxy HTTPS sans `--forwarded-allow-ips`, l'interface peut recevoir 403 (à vérifier en production).
3. `api.py:693-709` : `/versions` renvoie `200 []` pour un document inexistant (au lieu de 404).
4. `api.py:651` : `%` et `_` ne sont pas échappés dans la recherche `ILIKE`.
5. `worker.py:96` : `TimeoutExpired` n'est pas géré à l'arrêt.
6. `extract.py:119-121` : un texte « cid » illisible, que l'OCR ne remplace pas, finit en `done`.
7. `api.py:104-111` : le cookie de session contient la clé admin en clair ; pas de révocation au logout, pas de limite de tentatives.

**BoursaMind AI** (voir aussi l'annexe A)

8. `client_gateway.py:116-127` : la passerelle Q&R client ignore le corpus Collector et le moteur M03.
9. `control_api.py:22` : `ROOT` désigne `app/`, donc l'interface `/control` et `/admin/control/evaluation/*` sont inactives (bug A1).
10. `app/tessdata` est absent : OCR cassé sous Linux sans `TESSDATA_PREFIX` (bug A2).
11. `control_session.py` : `localhost:8001` codé en dur et sessions en mémoire (bug A4).
12. Routes `/ai/*` sans authentification ni limite de débit, dont des écritures dans `financial.db` : à protéger avant toute exposition (annexe A, Sécurité).

**Platform**

13. `docker-compose.yml` et `docker-compose.prod.yml` : aucune variable `BOURSAMIND_AI_*`, donc `boursamind_ai_enabled=False` et le chat IA renvoie 503 (`ai_chat_orchestration.py:59-60`). À vérifier : un `.env` monté via `config.py:15-57` pourrait les fournir.
14. `boursamind_ai_client.py:83-88` refuse tout `http://` hors localhost. `collector_pro.py:96,172` impose HTTPS sur le port 443 et une IP publique. Les URL de réseau Docker interne ou privé (`http://boursamind-ai:8000`) sont donc impossibles. Bloquant pour une cohabitation sur le même VPS.
15. `ai_chat_orchestration.py:197-208` : une exception hors `BoursaMindAIError` après réservation laisse l'usage à `reserved` et le quota consommé.
16. Beat vide par défaut : la synchronisation Collector, l'indexation et le sentiment ne tournent pas automatiquement (à vérifier si c'est voulu).
17. `to_send.rar` (110 Mo) n'est pas ignoré par `.gitignore` : risque de commit accidentel.

## 7. Code et fichiers redondants

- **Platform, IA embarquée** (contraire à la cible) :
  - `engine/` et `api/engine/routes.py` (environ 9 500 lignes, routes `/v1`) ;
  - `agents/assistant.py` (1 403 lignes, `AsyncOpenAI`) ;
  - `services/research_workflow_service.py` (OpenAI) ;
  - `services/chat_service.py`, `rag_service.py`, `ai_router.py` ;
  - `rag/retrieval.py`, `models/document_chunk.py` (pgvector) ;
  - `sentiment/ollama_classifier.py` (appel direct `/api/generate`) ;
  - évaluations Qwen (`backend/evals`).
- **Platform, extraction et parsing** (doublon de Collector et de BoursaMind AI) :
  - `document_processing.py` (pypdf et OCR Tesseract) ;
  - `domains/bvmt/parsers/*` (environ 1 450 lignes) et `domains/bvmt/services/*` (environ 600) ;
  - `data_sync.py` ;
  - `canonical_financials.py`, `fundamentals_service.py`, `financial_document_intake.py`, `figure_validation.py`, `collector_financial_intake.py`.
  - La collecte web directe a bien été retirée (`scrapers/` et `payments/` ne contiennent plus que `__pycache__`).
- **Platform, deux clients IA concurrents** : `boursamind_rag_client.py` (ancien) et `boursamind_ai_client.py` (nouveau).
- **Collector** :
  - `POST /api/chat` (LLM NVIDIA) ;
  - `CODE_COMPLET.md` (112 Ko, instantané obsolète) ;
  - `VALIDATION.md` et README périmés (nombre de tests) ;
  - dans `D:` : 5 zips de test à la racine.
- **BoursaMind AI** : anciens pipelines (`app/rag`, `app/ai`, `financial_*`) à côté du moteur M03 ; détail dans l'annexe A.
- **Copies anciennes** : `D:\test\BoursaMind`, `workspace\BoursaMind-RAG`, `D:\BoursaMind\*`. À archiver hors du chemin de travail, après validation et sauvegarde ; ne rien supprimer pendant cette mission.
- **Docker** :
  - 3 piles de test `boursamind-m105-*` arrêtées, avec leurs volumes pgdata (environ 78 Mo chacun) ;
  - volumes `boursamind_*` vides (0 o) ;
  - 3 volumes anonymes.
  - Nettoyage possible plus tard, avec accord.

## 8. Dépendances entre services

```
Collector Pro ──(API lecteur X-API-Key : /api/changes, /api/documents[/{id}[/text|/file|/versions]])──► BoursaMind AI
Collector Pro ──(même API lecteur, HTTPS 443 + IP publique imposés)──► Platform (data_sync, financial intake)
BoursaMind AI ──(/api/v1/rag/query, /api/v1/financial/analyze, Bearer + scopes)──► Platform (nouveau client, inactif)
Ancien BoursaMind-RAG ──(/v1/*, X-BoursaMind-RAG-Key)──► Platform (client historique, actif)
Platform ──► OpenAI (assistant, recherche, sentiment optionnel), Ollama direct (sentiment)
Collector Pro ──► NVIDIA API (chat d'archive)
```

Cible : Platform ne consomme que BoursaMind AI pour l'intelligence et Collector Pro pour les documents ; ni LLM ni parsing propres.

## 9. Compatibilité des contrats API

| Contrat | Compatibilité | Détail |
|---|---|---|
| Collector → AI (API lecteur) | **Compatible** | Routes et schéma identiques dans les deux lignées. L'AI accepte `done` et `ocr_review`. Pagination offset/limit ≤ 200 ; curseur monotone vérifié côté AI (`invalid_next_cursor`). `Retry-After` respecté. Délais : 25 s HTTP, téléchargements bornés. |
| Collector → Platform | Compatible côté routes | Mais HTTPS 443 et IP publique obligatoires : incompatible avec un Collector interne au VPS sans adaptation. `limit=20` sur `/api/changes`. Timeout de 20 s. |
| AI → Platform (nouveau, v1) | **Structurellement compatible, fonctionnellement non** | Chemins `/api/v1/rag/query` et `/financial/analyze` présents dans l'AI. Enveloppe `evidence_status` et `result` (answer, model, sources, limitation) compatible. Mais : (a) moteur ancien `financial.db` ; (b) `unavailable` sans liste blanche ; (c) les preuves `calculations` et `Operand` attendues par Platform ne sont pas produites par le moteur M03 ; (d) URL interne `http://` refusée ; (e) variables absentes des compose. Les routes `/ai/collector/*` ne sont pas appelées par Platform. |
| Ancien RAG → Platform | Incompatible avec la cible | `/v1/*` et `X-BoursaMind-RAG-Key` n'existent pas dans BoursaMind AI. |
| Authentification | Hétérogène | Collector : `X-API-Key`. AI : Bearer et scopes (passerelle), aucune authentification sur `/ai/*` (usage local). Platform : JWT. |
| Versionnement | Partiel | Seule la passerelle AI porte un contrat explicite (`v1`, `BOURSAMIND_AI_CONTRACT`). L'API Collector n'est pas versionnée. |
| Gestion d'erreurs | Hétérogène | Collector : `{"detail"}` avec 404, 409, 410. AI passerelle : `{request_id, error}` et `X-Request-ID`. Platform : mappe les statuts vers des codes. |

## 10. Données à préserver (migration)

| Donnée | Emplacement | Taille / état | Traitement |
|---|---|---|---|
| Base Collector (sources, jobs, documents, versions, **changes et sync_clock**) | VPS, volume `postgres` (production) ; aucune copie locale | non mesuré (`/opt/collector-pro` en accès refusé) | Sauvegarde `pg_dump` ; **ne jamais réinitialiser `sync_clock`/`changes`**, car le curseur de l'AI en dépend |
| Documents Collector (`blobs`, `sources`, `text`) | VPS, volume `documents` | non mesuré | Copie en conservant les liens physiques (`rsync -H` / `tar`) |
| Catalogue de synchronisation AI, checkpoint, réconciliation | `boursamindAI\.sync4-final-20261208\ingestion_catalog.sqlite` | dans 1,3 Go (racine sync) | Sauvegarde à froid (worker arrêté) |
| ChromaDB + embeddings (94 504 chunks) | `.sync4-final-20261208\vectors` | dans 1,3 Go | Volume persistant ; re-calculable mais coûteux |
| Observations financières dérivées | `.sync4-final-20261208\collector_financials.sqlite` | 31 Mo | Re-calculable (`build`) ; sauvegarder par confort |
| Cache OCR | `.sync4-final-20261208\ocr_cache` | — | Re-calculable |
| Historique financier et clés clients | `storage\databases\financial.db` (1,2 Mo), `client_api.sqlite` (52 Ko : clés clients et usage), `storage\documents` et `storage\releases` | environ 10 Mo | **À préserver** (jamais écrit par M03) |
| Data lake BVMT historique | `storage\lake\` (`catalog.sqlite` 174 Mo, `raw`, cache OCR) | 1,9 Go | **À préserver** : non reconstructible sans l'ancienne collecte |
| Archives de missions | `storage\backups\` | 287 Mo | Archive à conserver hors du VPS |
| Modèles Ollama | profil utilisateur | 639 Mo et 6,6 Go | Re-téléchargeables (versions à figer) |
| Platform PostgreSQL (comptes, rôles, abonnements, portefeuilles, paper trading, journaux, chats, rapports, réglages, intégrations chiffrées) | volume `boursamind-local_postgres_data` (90 Mo localement) ; production sur le VPS | — | `pg_dump` ; **conserver `SECRETS_MASTER_KEY`**, sans quoi les secrets d'intégration chiffrés sont perdus |
| Pièces jointes Platform | volume `uploads_data` (vide localement) ; S3 pour les rapports en production | — | Copie du volume ou du bucket |
| Redis Platform (quotas IA) | `redis_data` | 769 o | Perte tolérable |
| Sauvegardes existantes | `D:\BoursaMind-backups\{M01 201 Mo, M02 2,1 Go, M03 2,0 Go}` | — | À conserver hors git |

Dans git : code, migrations, Dockerfiles, compose, `deploy/`, `.env*.example`, configuration (`config/*.json`), tests et fixtures légers.

Jamais dans git :
- les `.env*` ;
- les bases (`*.sqlite`, `*.db`), ChromaDB, `storage/`, `.sync4-*` ;
- les modèles, les sauvegardes ;
- `to_send.rar`, les zips de test, `artifacts/`, les caches.

## 11. Risques de migration

1. **Curseur Collector** : restaurer Collector sans `changes` et `sync_clock` casse la synchronisation de l'AI (`invalid_change_cursor`). Il faudrait alors une réconciliation complète.
2. **Deux lignées Collector** : la production tourne sur `81e3e48` (OCR 20 pages, `ocr_review`), le candidat est `a4ff8dc`. Le schéma est identique, donc pas de migration de base. Après déploiement, il faut remettre en file `needs_ocr` et `ocr_review` (82 + 42 documents) ; l'AI les ré-indexera.
3. **BoursaMind AI non conteneurisé** : code Windows (sous-processus, mise en veille, PowerShell) à rendre Linux. Ollama GPU indisponible sur le VPS OVH (à vérifier) : sur CPU, l'embedding et Qwen sont beaucoup plus lents (M01 : GPU 36 fois plus rapide).
4. **Contrats Platform ↔ AI** : brancher le nouveau client sur le moteur M03 ; accepter les URL internes ; retirer l'ancien client `/v1/*` ; arrêter l'ancien BoursaMind-RAG sur le VPS seulement après bascule.
5. **Platform sans tests** dans la version candidate : régressions non détectables lors du nettoyage des doublons IA.
6. **Secrets** : `SECRETS_MASTER_KEY`, `READER_API_KEY` (partagée avec l'AI), `API_KEY`, `POSTGRES_PASSWORD` et clés JWT doivent être transférés hors git. Des `.env` réels existent dans `D:\BoursaMind`.
7. **Services concurrents sur le VPS** : ancien BoursaMind-RAG (port 8002) et minuteries de collecte de Platform (`/usr/local/lib/boursamind-collector`), relevés lors de l'audit de reprise. Il faut les retirer pour éviter un double scraping.
8. **Travail non commité ou non poussé** : Platform (client IA, tests, commit `e427e75`), Collector (`a4ff8dc`), AI (aucun remote). Risque de perte.

## 12. Travaux nécessaires (missions suivantes)

**Collector Pro** (missions 03, puis 10)

- Pousser la branche `a4ff8dc` après revue.
- Porter `compose.production.yaml` (overlay), `tzdata`, la documentation `BVMT_SCHEDULE_*` et les tests présents seulement dans `D:`.
- Corriger les bugs 1 à 7.
- Décider du sort de `/api/chat` (retrait recommandé : l'IA relève de BoursaMind AI).
- Après déploiement : `--requeue needs_ocr ocr_review`.

**BoursaMind AI** (missions 04, puis 07, 09 et 11)

- Créer le remote GitHub.
- Écrire le Dockerfile et le compose (worker unique et API), rendre le code compatible Linux.
- Brancher la passerelle `/api/v1/*` sur le moteur M03 (ou exposer `/ai/collector/*` via la passerelle avec scopes et preuves conformes au schéma de Platform).
- Points ouverts de M03 :
  - 182 identités en échec et 60 conflits documentaires ;
  - 52 états et 28 rapports sans valeur ;
  - valeurs EXTRACTED potentiellement fausses (Cellcom, SFBT part du groupe) ;
  - 2 abstentions de Qwen ;
  - mesure de latence pendant l'import ;
  - OCR arabe tributaire du Collector déployé.
- Corriger les bugs 9 à 12 : chemin de `control_api`, tessdata, session liée à localhost, authentification et limite de débit sur `/ai/*`.
- Ajouter les variables manquantes à `.env.example` et définir `BOURSAMIND_COLLECTOR_ROOT` explicitement.
- Nettoyer les anciens pipelines (annexe A) et préserver `storage/lake` (1,9 Go) et `client_api.sqlite`.

**Platform** (missions 05, puis 12)

- Commiter le client IA et ses tests.
- Restaurer une suite de tests et une CI depuis `D:`.
- Ajouter `BOURSAMIND_AI_*` aux compose et à `.env.example`.
- Autoriser les URL internes (allowlist d'hôtes).
- Migrer le chat, le RAG, la recherche et le sentiment vers BoursaMind AI, puis retirer `engine/`, l'assistant OpenAI, l'appel Ollama direct, pgvector et `document_processing` / l'OCR.
- Retirer le parsing d'états financiers au profit de `/ai/collector/financials/*`.
- Ignorer `to_send.rar` et `artifacts/`.
- Corriger les bugs 13 à 17.
- Remettre la documentation à niveau.

**Écosystème** (missions 06, 08, 13 à 18)

- Contrats versionnés (OpenAPI) pour les trois services, authentification de service unifiée, plan de sauvegarde et restauration, ordre de bascule sur le VPS, retrait de l'ancien RAG et des minuteries.

## 13. Avancement des 18 missions (plan officiel)

Plan officiel transmis avec la mission 02, qui remplace la proposition initiale. Les problèmes fonctionnels, comptables, architecturaux et de sécurité relevés ici sont corrigés pendant les missions 03 à 06, avant la publication GitHub (07).

| # | Mission officielle | Éléments de ce rapport qui s'y rattachent | État |
|---|---|---|---|
| 01 | Audit des trois projets locaux | Ce rapport | **PASS (validée)** |
| 02 | Comparaison Local / GitHub / VPS | Lignées Collector, copies anciennes, données du VPS | PASS (rapport livré, en attente de validation) |
| 03 | Nettoyage de Collector Pro | §12 Collector : bugs 1-7, `/api/chat`, overlay de production, tzdata, docs | À faire |
| 04 | Nettoyage de BoursaMind AI | §12 AI : bugs 8-12, anciens pipelines, points ouverts M03, préparation Linux | À faire |
| 05 | Nettoyage de BoursaMind Platform | §12 Platform : bugs 13-17, IA embarquée, parsing/OCR, clients RAG, tests | À faire |
| 06 | Tests et audit des trois projets | Suites de tests, CI, contrats (§9), sécurité | À faire |
| 07 | Publication des nouvelles versions sur GitHub | Remote AI, branches Collector et Platform | À faire |
| 08 | Sauvegarde complète des données du VPS | §10 (Collector, Platform, `SECRETS_MASTER_KEY`) | À faire |
| 09 | Préparation de la nouvelle infrastructure Docker | Dockerfile AI, réseaux internes, URL internes (bug 14) | À faire |
| 10 | Déploiement du nouveau Collector Pro | Requeue `needs_ocr`/`ocr_review`, conservation du curseur | À faire |
| 11 | Déploiement du nouveau BoursaMind AI | Ressources CPU, modèles, corpus | À faire |
| 12 | Déploiement du nouveau BoursaMind Platform | Migrations Alembic, variables `BOURSAMIND_AI_*` | À faire |
| 13 | Connexion des trois services | §8 et §9 | À faire |
| 14 | Migration et validation des données | §10 et §11 | À faire |
| 15 | Suppression des anciennes versions | Ancien BoursaMind-RAG, minuteries, copies anciennes (§7) | À faire |
| 16 | Sécurisation du VPS | Authentification `/ai/*`, pare-feu, secrets | À faire |
| 17 | Tests d'intégration et de performance | Latence d'import et de réponse (point ouvert M03) | À faire |
| 18 | Audit final de production | — | À faire |

Correction apportée par la mission 02 : la production de Collector ne tourne pas sur un commit unique `81e3e48`. Ce commit n'est qu'un instantané (19 novembre) de trois variantes de code distinctes pour `api`, `worker` et `extractor`. Voir ECOSYSTEM-MISSION-02-VERSION-COMPARISON.md.

## 14. Verdict

**PASS.** Les trois versions candidates sont identifiées avec preuves (git, pile Docker en marche, diff des lignées). L'architecture, les contrats, les données et les risques sont établis à partir du code et de sondes réelles. Les tests sont rejoués : Collector 35/35, AI 200/200.

Limites de l'audit :
- les données de production sur le VPS (Collector, Platform) n'ont pas été mesurées, faute d'accès en lecture à `/opt/collector-pro` et conformément au périmètre local ;
- les tests Platform n'ont pas été exécutés : la version candidate n'en contient pas, à part 22 tests non suivis ;
- le contenu de `to_send.rar` et des `.env` n'a pas été ouvert.

---

## Annexe A — Audit de code de BoursaMind AI

Analyse AST du graphe d'imports, sans exécuter les modules ni ouvrir de base. Points clés vérifiés par sondage : `control_api.py:22`, `document_pipeline.py:18`, `control_session.py`, `config.py:43`.

**Points d'entrée** : `app.rag_backend.main` (API) et `app.ingestion.collector_sync` (worker).

**Modules orphelins** (seulement utilisés par les tests ou en CLI) :
- `app/ai/*` (analyse hybride, évaluation) ;
- `app/rag/*` (`hybrid_retrieval`, `local_client`, `rag_integration`) ;
- `app/evidence/evidence_guard.py`, `app/data/build_dataset.py` ;
- dans `rag_backend` : `ingest.py`, `review_cli.py`, `review_bootstrap.py` (Windows seulement), `collector_market_adapter.py`, `lake_feed.py`.

**Redondances** :
- trois pipelines RAG : index JSON `rag.py`/`retrieval.py`, Chroma `collector_rag.py` (actuel), `app/rag/hybrid_retrieval.py` (orphelin) ;
- trois moteurs financiers : historique `financial_*` sur `financial.db` (environ 25 modules), Collector `financial_statements` + `collector_financials`, saisie client `financial_engine.calculate_financials` + `swot_engine` ;
- deux `grounded_answer` (`main` et `collector_rag`).

**Routes et authentification** :
- **Sans authentification** :
  - `main.py` : `/health`, `/ai/financial-analysis`, `/ai/swot`, `/ai/chat`, `/ai/ask-document` ;
  - `/ai/financial/*` (12 routes, dont les **écritures** `POST /extract`, `/validation-revisions`, `/feedback`) ;
  - `/ai/collector/*` (15 routes).
- **Jeton Bearer (SHA-256) ou cookie `bm_control` avec rôles** : `/admin/financial/*`, `/admin/control/*`, `/admin/ingestion/*` (administrator).
- **Session** : `/admin/session/*`.
- **Session administrator** : `/admin/client-api/*`.
- **Clé client avec scopes et quotas** : `/api/v1/*`.

**Dépendances** : toutes celles de `requirements.txt` sont utilisées, aucune ne manque.
- Outils externes : Tesseract, Ollama.
- Variables absentes de `.env.example` : `OLLAMA_EMBED_MODEL`, `*_SHA256` (×3), `BOURSAMIND_CERTIFY_QWEN`, `BOURSAMIND_{MAX_ATTEMPTS, INTERACTIVE_WAIT, EXTRACT_TIMEOUT, DOWNLOAD_TIMEOUT, EMBED_BATCH}`.

**Collecte web : aucune.** `httpx` ne sert qu'à appeler Ollama, l'API Collector et BoursaMind elle-même. BeautifulSoup parse seulement le HTML reçu de Collector. Ni Playwright ni requests ne sont utilisés.

**Tests** : 18 fichiers.
- Non couverts : les routes HTTP `/ai/collector/*` (seule la logique interne est testée), `/admin/client-api/*` et `client_store` (quotas, rotation et révocation des clés), plusieurs `/ai/financial/*`, `bvmt_deep`/`lake_*`, OCR sous Linux.

**Sécurité** :
- **Le point critique pour un déploiement** : les routes `/ai/*` n'ont **aucune authentification ni limite de débit**. Conséquences :
  - écritures dans `financial.db` possibles sans authentification ;
  - appels Qwen coûteux possibles sans limite (risque de déni de service).

  Avant toute exposition, il faut réserver ces routes au localhost ou au réseau interne, ou les protéger.
- **Points sains** :
  - pas de CORS (requêtes cross-origin refusées) ;
  - jetons stockés en SHA-256 et comparés avec `hmac.compare_digest` ;
  - contrôles de path traversal corrects ;
  - SQL paramétré (f-strings limitées à des constantes ou listes blanches) ;
  - aucun secret versionné.

**Compatibilité Linux** :
- API et worker portables : `SetThreadExecutionState`, `taskkill`, `CREATE_NEW_PROCESS_GROUP`, `msvcrt` et `_setmaxstdio` ont tous un repli POSIX.
- Sans équivalent Linux :
  - la revue locale par SID Windows (`financial_review_auth.py:33-61`) ; la voie HTTP Bearer, elle, est portable ;
  - `review_bootstrap.py` ;
  - `scripts/*.ps1` (aucun script shell ni unité systemd).

**Bugs** :
- A1. `control_api.py:22` : `ROOT = parents[1]` désigne `app/`, où `admin-ui/dist` et `evaluation/` n'existent pas (vérifié). Le montage `/control` (`main.py:53`) n'est jamais actif et `/admin/control/evaluation/*` renvoie toujours 404. C'est une régression de la restructuration. Ces dossiers n'existent que dans `workspace\BoursaMind-RAG` : `admin-ui/` (Vite) et `evaluation/` (226 Mo).
- A2. `document_pipeline.py:18` et `bvmt_deep.py:326` désignent `app/tessdata`, absent (vérifié ; ce dossier de 5,1 Mo n'existe que dans l'ancienne copie). Sous Linux, l'OCR échoue avec `OCRUnavailable` si `TESSDATA_PREFIX` n'est pas défini.
- A3. `config.py:43` : la valeur par défaut de `BOURSAMIND_COLLECTOR_ROOT` est le dossier daté `.sync4-final-20261208`. À définir explicitement en production.
- A4. `control_session.py` : hôte et origine `localhost:8001` codés en dur (vérifié), sessions en mémoire. Ne fonctionne ni derrière un domaine ou un proxy, ni avec plusieurs workers.
- A5. (à vérifier) `FinancialStore.connect` crée dossier et tables à chaque connexion, avec une instance créée à l'import : sur un volume en lecture seule, les routes `financial.db` renverraient 503.
- A6. (à vérifier) `ingestion_admin_api.py:54` : `Path.is_reserved()` est déprécié depuis Python 3.13 (simple avertissement).
- A7. `/api/v1/rag/query` passe par le moteur historique (voir le bug 8).
- Divers : `README.md:21` cite `docs/pending/`, qui n'existe pas ; `storage/database/` est vide.

**Fichiers suivis** : 140 fichiers, le plus gros est `data/training/train.jsonl` (282 Ko). Aucune donnée lourde n'est versionnée ; `.gitignore` couvre `storage/`, `.sync4-*` et `*.sqlite`.

**Données** (tailles mesurées avec `du`, aucune base ouverte) :

| Chemin | Taille | Statut |
|---|---|---|
| `.sync4-final-20261208/` (catalogue 11 Mo, `collector_financials` 31 Mo, `vectors/`, `ocr_cache/`, logs environ 14 Mo) | 1,3 Go | À préserver (corpus actif) ; logs jetables |
| `storage/lake/` (`catalog.sqlite` 174 Mo, `raw/`, `bvmt_ocr_cache/`) | 1,9 Go | **À préserver** : data lake BVMT historique, non reconstructible sans l'ancienne collecte |
| `storage/backups/` | 287 Mo | Archive, peut sortir du VPS |
| `storage/databases/` : `financial.db` 1,2 Mo, **`client_api.sqlite`** 52 Ko (clés clients et usage), ancien catalogue 20 Ko | 1,3 Mo | À préserver |
| `storage/documents/` (4 PDF sources de `financial.db`), `storage/releases/` (release certifiée) | 8,7 Mo | À préserver |
| `storage/vectorstore/…qwen3_06b`, `storage/indexes/rag_index.json` | 36 Mo | Régénérables |

**Anciennes copies** :
- `workspace\BoursaMind-RAG` est l'ancêtre direct (même code, à plat dans `app/`). On n'y trouve en plus que 8 modules ML ou backfill, `admin-ui/`, `evaluation/`, `tessdata/` et `data/` (1,9 Go).
- `D:\BoursaMind\BoursaMind-RAG` est un autre projet, un RAG multi-tenant avec pgvector, **sans lien de code** avec BoursaMind AI. Seuls son Dockerfile et ses compose peuvent servir de modèle.

## Annexe B — Platform : précisions

- Diff entre la version candidate et `D:\BoursaMind\BoursaMind` : 539 fichiers seulement dans `D:`, 108 seulement dans la version candidate, 187 différents.
  - La version candidate est plus récente : migrations `0075` à `0087`, stratégies, financial intake, readiness des workers, systemd.
  - Seulement dans `D:` : scrapers, connecteurs BCT/CMF et module météo (retirés volontairement), suite de tests et CI, README, ressources de marque, plusieurs pages frontend, `.env*` réels.
  - `rag_response_generation.py` (LLM NVIDIA) n'existe que dans `D:`, non suivi : à ne pas porter.
- Variables Platform (noms) : `ENVIRONMENT`, `DEBUG`, `APP_MODE`, `POSTGRES_*`, `DATABASE_URL`, `DATABASE_POOL_*`, `REDIS_URL`, `REDIS_PASSWORD`, `SECRET_KEY`, `SECRETS_MASTER_KEY`, `CORS_ORIGINS`, `TRUSTED_HOSTS`, `TRUSTED_PROXIES`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS`, `PASSWORD_*`, `LOGIN_*`, `RATE_LIMIT_*`, `SECURITY_HEADERS_ENABLED`, `EMAIL_*`, `SMTP_*`, `FRONTEND_BASE_URL`, `DEFAULT_ADMIN_*`, `UPLOAD_DIR`, `MAX_UPLOAD_SIZE_MB`, `MAX_ATTACHMENTS_PER_TICKET`, `SUBSCRIPTION_REQUESTS_ENABLED`, `CONTACT_RATE_LIMIT_PER_HOUR`, `OPENAI_*`, `EMBEDDING_DIM`, `ASSISTANT_*`, `SENTIMENT_*`, `ENGINE_*`, `BOURSAMIND_RAG_*`, `COLLECTOR_PRO_*`, `BEAT_CORE_SCHEDULE_ENABLED`, `WORKER_CONCURRENCY`, `SCHEDULER_INTERVAL_SECONDS`, `CELERY_TASK_ALWAYS_EAGER`, `ALERT_*`, `WEATHER_*`, `REPORT_ARTIFACT_S3_*`, `BOURSAMIND_BACKEND_IMAGE`, `BOURSAMIND_FRONTEND_IMAGE`, `DOMAIN`, `API_DOMAIN`, `AI_DOMAIN`, `BOURSAMIND_AI_*`.
- Déploiement prévu (`deploy/`) : systemd sous `/www/wwwroot/BoursaMind-V2` (aaPanel). nginx : `boursamind.tn` vers le port 3000, `api.` vers 8000, `ai.` vers 8001.
