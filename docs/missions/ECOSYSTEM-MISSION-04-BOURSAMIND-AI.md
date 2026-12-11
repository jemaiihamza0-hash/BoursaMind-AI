# ECOSYSTEM — MISSION 04 : BoursaMind AI, nettoyage final, sécurité et intelligence financière

Date : 2026-12-09.

Base de départ : `Desktop\boursamindAI`, branche `main`, commit `b97862e` (M03-FINAL). Le travail s'est fait dans un worktree séparé, `D:\BoursaMind-work\m04\repo`, sur la branche `eco-m04` (10 commits locaux, voir le §13).

## Conditions respectées

- Aucun push GitHub, aucun déploiement, aucune modification du VPS ni des services de production.
- Je n'ai ni arrêté ni redémarré le worker de production (PID 9828 et son enfant 46308, lancés à 14:08 depuis le checkout principal). **Il s'est arrêté avec la machine, lors d'un arrêt brutal vers 21 h 46** (§15). Il n'est pas relancé : c'est à vous de le faire. Le checkout principal est resté sur `b97862e` ; aucun fichier suivi n'y a changé. Seul ce rapport y a été ajouté, non suivi, à côté des rapports 01 à 03.
- Aucune base active ouverte en écriture : `financial.db` n'a pas été ouvert, et aucune transaction n'a été tenue sur le catalogue du worker. Toutes les reconstructions et mesures ont tourné sur des copies (`D:\BoursaMind-work\m04\corpus` et `D:\BoursaMind-work\m04\bench`).
- Aucun secret affiché. `COLLECTOR_READER_API_KEY` n'a jamais été lue. Les clés de test (API locale, Collector local) sont aléatoires et restent dans `D:\BoursaMind-work\m04\tmp`.
- Aucun service d'IA payant. Seuls des modèles Ollama locaux sont utilisés (`qwen3-embedding:0.6b`, `qwen3.5:9b-q4_K_M`, et `qwen3:4b`, téléchargé pour la comparaison).
- Aucun scraping. Les données viennent uniquement de Collector.
- Sauvegarde avant toute suppression : `D:\BoursaMind-backups\ECO-M04` contient un bundle Git, une archive de l'arbre de travail, une copie de `client_api.sqlite` et les archives `data/training`. Les sommes SHA-256 ont été revérifiées en fin de mission : 13 fichiers OK.
- Aucun `docker system prune` ni `volume prune`. La pile Collector de test (projet `collector-m04-ai`) a été arrêtée avec `docker compose down -v`, qui ne retire que ses deux volumes de test.
- Aucune commande sudo n'a été nécessaire.

## 1. Architecture avant / après

| Aspect | Avant (`b97862e`) | Après (`eco-m04`) |
|---|---|---|
| Moteurs | Deux moteurs financiers vivants : l'ancien (`rag_backend/financial_*`, une trentaine de modules, liste blanche SHA-256) derrière `/api/v1/rag/query`, et le moteur M03 derrière les autres routes | **Un seul moteur**, `app/engine` (lecture des états, magasin, réponses). Toutes les routes l'utilisent. |
| Recherche | `rag_backend/collector_rag.py`, `retrieval.py`, `rag.py`, `app/rag/*` | `app/retrieval` (corpus, magasin vectoriel) |
| Ingestion | Synchronisation Collector + 4 chaînes historiques (`chroma_ingest`, `document_pipeline`, `ingestion_service`, `tracked_ingest`) | `app/ingestion` : la synchronisation Collector seulement (texte Collector d'abord, OCR local de repli) |
| API | `rag_backend/main.py` + passerelle client + API de revue + API du lac + API de contrôle | `app/api` : `main`, `public` (v1), `admin`, `keys`, `security`, `schemas` |
| Authentification | Plusieurs mécanismes parallèles : passerelle client, authentification de revue financière, session de contrôle séparée | **Un seul magasin** (`client_api.sqlite`) pour les clés, les rôles, les quotas et les sessions `/control` |
| Console | `/control` servie par un module séparé, chemin et session cassés sur `localhost:8001` | `app/control` (HTML/CSS/JS statiques), servie par la même API, même authentification |
| Prototypes | `app/ai`, `app/data`, `app/evidence`, `app/rag`, marché, SWOT, lac de données, apprentissage | Supprimés (sauvegardés) |

Une seule implémentation par fonction : moteur (`app/engine`), corpus (`app/retrieval`), synchronisation (`app/ingestion`), API (`app/api`), console (`app/control`), évaluation (`app/evaluation.py`), banc de performance (`app/benchmark.py`).

## 2. Fichiers supprimés, renommés et ajoutés

Bilan `main..eco-m04` : 150 fichiers, +6 787 / −14 752 lignes.

- **94 suppressions.**
  - 56 modules de `app/rag_backend` : ancien moteur financier, `bvmt_*`, `lake_*`, `market_*`, `swot_engine`, `semantic_evidence`, `verified_document_answer`, `review_*`, `control_session`, `financial_review_auth`, `client_admin`, `client_gateway`, `client_store`, `llm_release_policy`, `ollama_client`, etc.
  - Prototypes : `app/ai`, `app/data`, `app/evidence`, `app/rag`.
  - Ingestion historique : `chroma_ingest`, `document_pipeline`, `ingestion_admin_api`, `ingestion_service`, `tracked_ingest`.
  - `data/training` : 3 archives et 7 fichiers JSONL. Ils sont sauvegardés dans `D:\BoursaMind-backups\ECO-M04\data-training`, sommes vérifiées.
  - `scripts/run-local.ps1`.
  - 13 tests de l'ancien moteur.
- **13 renommages**, sans réécriture inutile :
  - `financial_statements` → `engine/statements` ;
  - `financial_answers` → `engine/answers` ;
  - `collector_financials` → `engine/store` ;
  - `collector_rag` → `retrieval/corpus` ;
  - `collector_eval` → `evaluation` ;
  - `ingestion_catalog` → `ingestion/catalog` ;
  - `financial_ocr` → `ingestion/ocr`, etc.
- **27 ajouts.**
  - API : `app/api/{main,public,admin,keys,security,schemas}.py`.
  - Console : `app/control/*`.
  - Moteur et ingestion : `app/engine/client_inputs.py`, `app/ingestion/{chunking,local_extraction}.py`, `app/llm.py`, `app/services.py`.
  - Banc : `app/benchmark.py`.
  - Contrat : `docs/openapi.json`.
  - Docker : `Dockerfile`, `.dockerignore`, `docker-compose.example.yml`.
  - Scripts Linux : `scripts/{serve-api,start-collector-watch,collector-tunnel}.sh`.
  - Tests : 4 nouveaux fichiers et la fixture des modèles v1 de Platform.
- **16 modifications** : configuration (`.env.example` réécrit avec les vraies variables), `README.md`, `requirements.txt`, synchronisation Collector, jeux d'évaluation, `config/issuers.json`.

## 3. Sécurité

Avant M04, trois mécanismes d'authentification coexistaient (constaté dans le code de `b97862e`) :
- `client_store` / `client_gateway` pour `/api/v1` : clés hachées, révocation, quotas, corps limités à 16 Kio ;
- `financial_review_auth` : fichier de politique séparé, porteurs SHA-256, pour les routes d'ingestion et de revue ;
- `control_session` : sessions en mémoire, origine figée sur `http://localhost:8001`, cookie `Secure` posé sur un chemin `/admin`. La console était donc inutilisable en HTTP local.

| Point | Avant (`b97862e`) | Après (`eco-m04`) |
|---|---|---|
| Identifiants | Trois magasins et politiques distincts (voir ci-dessus) | Un seul magasin, `client_api.sqlite`. Migration additive (`user_version=1`), anciennes clés conservées. Secrets hachés, jamais journalisés. |
| Rôles | Clients d'un côté, « administrator » de revue de l'autre | `admin`, `service`, `external`, avec des scopes par route |
| Quotas et révocation | Présents pour `/api/v1` seulement | Pour toutes les routes : quotas par minute, par jour et en appels simultanés au modèle, 429 avec `Retry-After`, révocation et suspension immédiates, sessions comprises |
| Transport | Aucune exigence HTTPS, aucune gestion des proxys | HTTP seulement depuis `BOURSAMIND_INTERNAL_NETWORKS` (loopback par défaut, réseau Docker privé à déclarer). HTTPS exigé ailleurs. `X-Forwarded-*` cru seulement des `BOURSAMIND_TRUSTED_PROXIES`. |
| Administration | Routes d'ingestion et de revue exposées sur la même API, protégées par la politique de revue | Routes admin et `/control` invisibles hors réseau interne (`BOURSAMIND_ADMIN_INTERNAL_ONLY=1`), et authentifiées |
| Session `/control` | En mémoire, cassée en HTTP local | Clé admin échangée contre un cookie `HttpOnly`, `SameSite=Strict` (`Secure` hors HTTP local), stocké dans `client_api.sqlite`. Jeton CSRF par session sur chaque écriture. Déconnexion. La clé n'est pas conservée par le navigateur. |
| Entrées | 16 Kio sur la passerelle client seulement | Limite globale `BOURSAMIND_MAX_BODY_BYTES` (64 Kio par défaut), validation Pydantic, erreurs JSON uniformes `{request_id, error}` |
| Abus | Limite des tentatives de connexion à la console | Limitation des échecs d'authentification par adresse, sur toutes les routes |
| CORS | Aucun en-tête | Liste blanche explicite (`BOURSAMIND_CORS_ORIGINS`), vide par défaut |
| En-têtes | CSP et `nosniff` sur l'application principale | CSP stricte (`default-src 'self'`, `frame-ancestors 'none'`), `nosniff`, `no-referrer`. `Cache-Control: no-cache` sur `/control`, pour que les correctifs soient visibles sans vider le cache. |
| Journal | — | Une ligne d'accès par requête (client, route, statut, durée), sans identifiant secret |
| Ancien moteur | `/api/v1/rag/query` filtrait par une liste de documents SHA-256 (`BOURSAMIND_CLIENT_RAG_SHA256`) | Plus de liste blanche ni d'ancien moteur : le moteur unique répond |

Vérifié en conditions réelles :
- sur l'API de test : session, 10 routes admin en 200, CSRF 403 sans jeton et 201 avec, déconnexion puis 401 ;
- dans le conteneur Linux : 401 sans clé et avec une clé fausse, admin 401 sans session, 403 « HTTPS requis » depuis un réseau non déclaré.

## 4. API et contrats (§5)

- `docs/openapi.json` est le contrat publié : 37 opérations, 17 publiques sous `/api/v1` et 20 d'administration.
  - Schémas de sécurité `apiKey` (porteur `bm9_<id>.<secret>`) et `adminSession` (cookie `bm_session`). Les routes admin acceptent les deux.
  - Le test `test_published_contract_matches_the_application` échoue si l'application et le fichier divergent.
- Couverture demandée :
  - questions-réponses (`/answer`, `/rag/query`) ;
  - recherche documentaire (`/search`, `/documents`) et financière (`/financials/search`) ;
  - états (`/financials/{code}/statements`), indicateurs et ratios (`/financials/{code}`), historique ;
  - comparaisons (`/financials/compare`) et secteurs (`/sectors/{sector}`) ;
  - rapports (`/reports/analyze`), incohérences, couverture ;
  - statistiques, état de synchronisation (`/status`), santé (`/health`) ;
  - administration des clés.
- `/api/v1/rag/query` et `/api/v1/financial/analyze` gardent exactement le format v1 attendu par Platform. Les réponses sont validées dans les tests par une copie des modèles Pydantic de Platform. `rag/query` passe désormais par le moteur unique ; plus aucune route n'utilise l'ancien moteur.
- Contrats prêts pour la mission 05 : le fichier OpenAPI, la fixture des modèles v1 et le format d'erreur `{request_id, error}`.

## 5. Intelligence financière (§6)

Chiffres M03-FINAL actualisés sur la copie du corpus (« base ») puis reconstruits avec le code final (« build8 »). Le corpus est le même, seul le code change.

| Mesure | Base (`b97862e`) | Après M04 |
|---|---|---|
| Observations | 6 618 | 7 623 |
| dont VERIFIED (identités comptables vérifiées) | 3 389 | 3 850 |
| Émetteurs avec valeurs VERIFIED | 85 | 93 |
| Lignes d'états conservées (reconnues ou non) | 67 564 | 82 629 |
| États financiers sans valeur | 55 | 23 |
| Rapports annuels sans valeur | 28 | 23 |
| Documents sans aucune ligne | 44 | 20 |
| Observations en arabe (VERIFIED) | 166 (109) | 236 (125) |
| Conflits (deux VERIFIED différents) | 69 | 80 |
| Écarts (autres désaccords) | 229 | 276 |
| Valeurs servies (VERIFIED) | 4 417 (2 447) | 5 082 (2 769) |

### Corrections

- **Unités.**
  - Unité déclarée ailleurs dans le document : elle s'applique seulement aux pages d'état principal sans unité, jamais aux notes. Elle est enregistrée avec la mention « unité déclarée ailleurs ».
  - Arabe en ordre visuel (« دينار الف »).
  - « en dinars tunisiens », « unité : dinar ».
- **Millimes.** Une page en dinars dont la majorité des montants groupés portent trois décimales est lue en millimes exacts. Le bénéfice par action (« 1,694 ») ne suffit pas à faire passer une page en millimes. Chaque montant est lu comme un seul nombre, avec :
  - le signe ;
  - les espaces doubles ou fines (U+2009) entre groupes ;
  - un numéro de note possible avant le premier montant seulement, jamais avant un montant signé.
- **Périodes.**
  - Dates espacées.
  - En-têtes sur plusieurs lignes (mois en toutes lettres, seulement en repli).
  - En-tête répété (« 2025 2024 » puis « 31/12/2025 31/12/2024 ») lu comme un seul jeu de colonnes.
  - Une ligne de titre « Période du 1er janvier 2025 au 31 décembre 2025 » n'est plus prise pour l'en-tête.
- **Soldes intermédiaires de gestion.** Ces pages affichent trois blocs de colonnes côte à côte et ne sont plus lues. Cela a corrigé d'anciennes erreurs de la base : impôt STA −882 → −2 800 640 ; charges de personnel TPR −686 → −13 860 079.
- **Arabe.** Libellés lus dans les deux ordres de mots.
- **Valeurs contestées.** Deux valeurs VERIFIED différentes, venant de documents du même type, sont marquées `contested`.
  - Elles restent servies, avec leur source et une mention dans la réponse (FR, EN, AR).
  - Elles sont exclues des ratios et des calculs.
  - Une lecture fautive d'un rapport de gestion ne conteste pas un état audité.
  - Résultat : 21 valeurs servies contestées, chez CNT, ENNAKL, SOTUVER, TLF et WIFAK.
- Les montants en millimes sont répondus tels qu'imprimés : « 843 357 465,345 DT ».

### Contrôle de non-régression des valeurs servies (base → après)

- 677 nouvelles valeurs servies.
- 9 valeurs changées, toutes des corrections :
  - ALJAZIRA en millimes exacts ;
  - CELLCOM : valeurs absurdes du rapport annuel remplacées par l'état financier ;
  - ENNAKL et Land'Or : document plus fiable ;
  - STA et TPR : voir plus haut.
- 12 retirées : des lectures parasites de pages de soldes intermédiaires de gestion ou de notes (ARTES, ASSAD, SAM, SIMPA, SIMPAR).

**Régression trouvée et corrigée en cours de mission.** Le regroupement des millimes en un seul nombre (`1176c22`) perdait le signe des montants négatifs et ne reconnaissait pas les espaces fines.
- Conséquence : le bilan consolidé ECYCL 2024, des lignes SORIMEX et TLNET, et la variation de trésorerie ALJAZIRA disparaissaient.
- Correction : `2eb1da0`, avec tests. La reconstruction suivante retrouve toutes les valeurs, plus 15 corrections MPBS (millimes auparavant tronqués, par exemple un total d'actif de 80 676 164,310 au lieu de 0,252).

### Limites connues, non corrigées

- **SOTUVER.** Le total d'actif consolidé 2024 est mal lu sur une mise en page à trois colonnes. La valeur est marquée contestée, donc hors ratios.
- **États et rapports sans valeur (23 de chaque).** Dans la quasi-totalité des cas, les lignes ne sont pas reconnues ou les colonnes sont introuvables : il s'agit surtout de scans illisibles.
- **Identités comptables non vérifiées : 213.** Leurs valeurs restent EXTRACTED : servies, mais pas « vérifiées ».
- **59 documents non attribués à un émetteur.** Ils n'ont pas été examinés en détail.

## 6. Qualité des réponses et modèles (§7, §12)

**Les deux abstentions.** STB 2024 (commissaires aux comptes) et Poulina (stratégie) avaient deux causes :
- l'invite était orientée chiffres ;
- les sommaires (lignes pointillées) remontaient avant les vrais passages.

Corrections :
- nouvelle invite : les questions ouvertes sont résumées depuis les passages, les noms sont repris tels quels, l'abstention se fait par `citations=[]` ;
- pénalité de recherche pour les sommaires ;
- bonus pour les expressions-clés de la question ;
- glossaire EN/AR → FR pour la recherche (« statutory auditors » → « commissaires aux comptes », etc.).

Les deux questions sont maintenant répondues et citées.

**Banc étendu** de 38 à 54 questions, dont 16 nouvelles et indépendantes :
- banques, leasing, agroalimentaire, industrie, holding ;
- anglais et arabe ;
- comparaison, hors corpus, commissaires aux comptes, président du conseil, stratégie.

| Mode (corpus copié, store après M04) | Résultat |
|---|---|
| Moteur + Qwen 3.5 9B (mode officiel) | **53/54** : chiffres 37/37, ratios 2/2, croissance 1/1, comparaisons 2/2, hors corpus 5/5, documentaires 6/7. FR 43/43, AR 4/4, EN 6/7. |
| LLM seul sur passages (sans moteur, pour comparaison) | 21/54 : chiffres 12/37, ratios 0/2 |

- Le seul échec, `en-doc-2` (« Who are the statutory auditors of BIAT for 2025? »), est une **abstention justifiée** : la recherche interlangue ne remonte pas la page, et le modèle n'invente rien.
- Latences du mode officiel : p50 inférieur à 0,01 s (la plupart des questions sont chiffrées et calculées sans modèle) ; p95 9,0 s ; max 31,7 s pour la première génération, qui charge le modèle.

**Choix des modèles** (GPU RTX 5050 portable, mêmes passages) :
- **Qwen 3.5 9B** : meilleur rappel documentaire (STB, Poulina, président SFBT). À garder par défaut.
- **Qwen3 4B** : 2 à 3 fois plus rapide (STB 14 s contre 31 s ; Poulina 4,9 s contre 12,4 s), mais il manque le président de la SFBT. Option pour une machine modeste.
- **Sans LLM** (`BOURSAMIND_GENERATION=off`) : les réponses chiffrées sont identiques, puisque calculées par le moteur. Les questions documentaires renvoient les passages cités (`documentary_context`, environ 1,3 s).
- **Inférence distante** : `OLLAMA_BASE_URL` (génération) et `OLLAMA_EMBED_URL` (embeddings) sont séparés. Ils peuvent pointer vers une autre machine du réseau privé, sans service payant.
- **Garde-fous de charge** : `BOURSAMIND_LLM_CONCURRENCY` (générations simultanées) et `BOURSAMIND_MODEL_QUEUE` (file d'attente, puis 503).

**Mesure sans GPU** (approximation du VPS : Ollama forcé sur le processeur, 6 threads, question nouvelle, environ 1 500 jetons de passages, 200 jetons de réponse) :

| Modèle | Lecture du contexte | Écriture | Réponse complète |
|---|---|---|---|
| `qwen3-embedding:0.6b` | — | — | 0,12 s par question ; 14 s par lot de 32 morceaux à l'import |
| Qwen3 4B | 49 jetons/s | 7,5 jetons/s | ~60 s |
| Qwen 3.5 9B | 30 jetons/s | 5,7 jetons/s | ~85 s |

**Conclusion pour le VPS (6 vCPU, ~11 Gio, sans GPU)** :
- La recherche et les réponses chiffrées restent rapides, l'embedding d'une question ne coûtant que 0,12 s.
- La génération locale n'est pas interactive : une minute ou plus par réponse, même avec le 4B.
- À trancher en mission 11 : mode extractif par défaut (`BOURSAMIND_GENERATION=off`), 4B en file d'attente pour un usage occasionnel, ou génération et embeddings sur une machine du réseau privé dotée d'un GPU (`OLLAMA_BASE_URL`, `OLLAMA_EMBED_URL`).
- Toutes ces configurations existent déjà ; aucune ne demande de service payant.
- L'import sur processeur seul sera aussi plus lent (environ 0,45 s par morceau à embarquer).

## 7. Intégration Collector (§8)

Testée contre un vrai Collector Pro local, au commit `6ac30c9` validé en M03. L'image `collector-pro:m03` correspond au code (empreintes comparées). Le test utilisait la pile db, init-db, api et extractor, sans worker de collecte : aucun scraping.

- Trois documents de test ont été publiés en texte seul (`text_only: 3`, `downloaded: 0`) : un PDF texte, un PDF image lu par l'OCR de Collector, et une page HTML.
- **Attente de l'extraction.**
  - Extracteur arrêté, nouvelle version injectée : le document passe en `awaiting_extraction`, sans téléchargement, et la version publiée précédente reste servie.
  - Extracteur relancé : l'événement `document.extracted` arrive (curseur 8) et le document est publié.
- Les tentatives montrent `source: collector`, `downloaded: False`.
- Repli local (téléchargement de l'original puis OCR des seules pages non lues) uniquement après le délai `BOURSAMIND_EXTRACTION_WAIT` ou sur `needs_ocr`. Il est couvert par les tests.
- File persistante : la file d'attente admin (`/admin/sync/requests`) est consommée par le worker, et le rejeu du journal est idempotent. Reprise après arrêt sur SIGTERM.

## 8. Console `/control` (§9)

- Chemin et session corrigés sur `localhost:8001/control/`. La console est servie par la même API et utilise la même authentification ; il n'y a pas de seconde interface.
- Elle gère : vue d'ensemble, clients et clés (création avec affichage unique du jeton, suspension, révocation), usage, audit, documents, vecteurs, erreurs, couverture et conflits financiers, demandes de synchronisation.
- Correctifs de fin de mission (`df8877d`) :
  - la navigation est cachée avant la connexion (la règle `nav { display: flex }` l'emportait sur `hidden`) ;
  - l'aide indique la bonne commande, `python -m app.api.keys create-client --name … --owner … --kind admin` ;
  - `Cache-Control: no-cache` est envoyé sur `/control`.
- Vérifiée dans un navigateur réel : page de connexion sans erreur CSP, navigation cachée, texte à jour.

## 9. Performance (§10)

Banc reproductible, `python -m app.benchmark run --root <copie> --documents 20 --rounds 3 --generation 4` (`app/benchmark.py`, `4c34018`/`0b8aebe`).
- Il ne tourne que sur une copie marquée `BENCHMARK_COPY`, ici `D:\BoursaMind-work\m04\bench`, issue de la copie du corpus. Le corpus actif n'est pas touché.
- Il mesure les mêmes requêtes à vide, puis pendant un import réel lancé dans un processus séparé :
  - Collector en mémoire servant le texte de vraies pages du corpus ;
  - vrais embeddings, vraies écritures Chroma sous le verrou du magasin ;
  - priorité interactive, comme en production.
- Machine : ce portable (16 cœurs logiques, RTX 5050 portable), Ollama local, worker de production arrêté (voir le §15).

| Classe | Requêtes (à vide / pendant l'import) | À vide p50 / p95 / p99 / max | Pendant l'import p50 / p95 / p99 / max |
|---|---|---|---|
| Recherche (embedding de la question, requête filtrée, reclassement) | 162 / 1 458 | 1,23 / 1,78 / 2,58 / 18,6 s | 0,75 / 1,93 / 3,78 / 6,2 s |
| Réponses chiffrées (moteur, sans modèle) | 126 / 1 134 | 6 / 13 / 27 / 30 ms | 5 / 11 / 18 / 25 ms |
| Génération documentaire (Qwen 3.5 9B) | 4 / 4 | 22,6 / 62,4 / 62,4 / 62,4 s | 11,6 / 17,5 / 17,5 / 17,5 s |
| Import | — | — | 20 documents publiés en 1 338 s (une passe), texte Collector seulement, 0 téléchargement |

Lecture :
- **Pendant un import, la lecture n'est pas dégradée.** La recherche reste sous 2 s au p95 et sous 4 s au p99. Les réponses chiffrées restent à quelques millisecondes.
- **Le worker cède le passage aux lectures.** Les lectures de cet essai étant continues, l'import est ralenti à environ 67 s par document. C'est le compromis voulu : la priorité va aux utilisateurs.
- Ce qui protège la lecture : priorité interactive (`interactive.priority`), écritures Chroma par lots sous verrou court, réouverture du client après écriture, une seule génération à la fois (`BOURSAMIND_LLM_CONCURRENCY=1`) avec une file bornée, et un catalogue SQLite en WAL avec des transactions courtes.
- **Défaut du banc, corrigé.** Les générations « à vide » incluent le chargement du modèle 9B (le maximum de 62 s), car l'échauffement ne posait qu'une question chiffrée. `0b8aebe` charge désormais le modèle avant la mesure. La valeur représentative est celle mesurée pendant l'import : p50 11,6 s.
- **Premier essai perdu.** Un premier essai avec 40 documents a été interrompu par l'arrêt brutal de la machine vers 21 h 46 (§15). La copie a été recréée et l'essai relancé avec 20 documents.

## 10. Linux et Docker (§11)

- **Image `boursamind-ai:m04`.**
  - Base `python:3.13-slim`, avec tesseract `fra` et `eng`, `curl` et `procps`.
  - Utilisateur non root (uid 10001). Code en lecture seule, `VOLUME /app/storage`.
  - `HEALTHCHECK` sur `/health`. Taille : 1,07 Go, dont l'essentiel vient de chromadb et de ses dépendances.
- **Tests sous Linux** (sources montées en lecture seule) : **98 réussis, 2 ignorés**. Les deux ignorés sont le test opt-in des modèles locaux et un test propre au cache HNSW de Windows.
- **Conteneur lancé sur un stockage vide.**
  - État `healthy` ; `/health` 200.
  - Arrêt propre sur SIGTERM : « Application shutdown complete ».
  - Les bases sont créées dans le volume.
- **Scripts Linux.**
  - `serve-api.sh` : migration des clés, puis uvicorn sans en-têtes de proxy implicites et avec un arrêt gracieux de 30 s.
  - `start-collector-watch.sh` : clé Reader lue depuis l'environnement, depuis un fichier `_FILE` ou depuis une invite sans écho ; un seul worker à la fois.
  - `collector-tunnel.sh`.
- `docker-compose.example.yml` déclare les services api et worker, le volume partagé, la clé Reader en secret fichier (`./secrets/`, ignoré par Git) et le réseau Docker en réseau interne.
- Chemins : tout passe par `BOURSAMIND_STORAGE_ROOT`, `BOURSAMIND_COLLECTOR_ROOT`, `BOURSAMIND_CLIENT_DB` et `TESSDATA_PREFIX`. Aucun chemin Windows codé en dur hors des valeurs par défaut locales.
- Le déploiement lui-même relève des missions 09 et 11.

## 11. Protection des données (§13)

- Git : aucune base, aucun `.env`, aucun secret, aucun modèle ni aucune archive suivis (contrôle `git ls-files`). Le plus gros fichier suivi fait 65 Ko.
- `.gitignore` et `.dockerignore` excluent `storage/`, les bases, `secrets/` et `.env`.
- Le magasin de production, `financial.db`, `client_api.sqlite` (clés et usage), Chroma, le catalogue, les points de reprise, les observations et les modèles n'ont pas été modifiés. Seules leurs copies ont servi au travail. Après l'arrêt brutal, le catalogue, le magasin financier et Chroma de production ont seulement été lus, en lecture seule et avec le worker arrêté, pour vérifier leur intégrité (§15).
- Le banc de performance refuse de tourner sur la racine configurée, sur une racine protégée, ou sur une copie sans fichier `BENCHMARK_COPY` (testé).
- Sauvegardes vérifiées : voir « Conditions respectées ».

## 12. Tests (§14)

| Exécution | Résultat |
|---|---|
| Windows, `.venv` du projet | 99 réussis, 1 ignoré (test opt-in des modèles locaux) |
| Linux, image `boursamind-ai:m04` | 98 réussis, 2 ignorés |
| Évaluation réelle (54 questions, Qwen 3.5 9B) | 53/54 |
| Collector Pro local réel | Publication en texte seul, attente d'extraction, événement, OCR Collector |
| API réelle (navigateur et HTTP) | Session, CSRF, routes admin, déconnexion |
| Banc de latence pendant un import réel | Voir le §9 |

Les tests couvrent :
- l'API : authentification, rôles et scopes, quotas, révocation, HTTPS et proxys, admin invisible, tailles, session et CSRF, journal sans secret, migration, contrat publié, format v1 de Platform ;
- Collector : attente d'extraction, événements, repli, `needs_ocr`, formats, file admin, rejeu ;
- le moteur : unités, millimes, périodes, arabe, valeurs contestées, soldes intermédiaires de gestion ;
- la recherche et les réponses ;
- le magasin vectoriel ;
- le banc de performance.

## 13. État Git

Branche `eco-m04` dans le worktree `D:\BoursaMind-work\m04\repo`, 10 commits locaux au-dessus de `main` (`b97862e`), non poussés. L'arbre de travail est propre.

```
0b8aebe M04 §10 : le banc charge le modèle de génération avant de le chronométrer
4c34018 M04 §10 : banc de latence reproductible pendant un import, sur copie marquée
2eb1da0 M04 §6 : montants en millimes signés, à espaces doubles ou fines
df8877d control: hide nav before login, no-cache console assets, correct admin key help
c87c3e0 M04 §5/§11 : contrat OpenAPI publié, préparation Linux/Docker, configuration documentée
1176c22 M04 §6 : montants en millimes lus sans ambiguïté, en-tête répété en dates complètes
2b22730 M04 §7 : réponses documentaires (abstentions STB/Poulina), recherche narrative, banc étendu
a2ef480 M04 §6 : unités, périodes et arabe des états financiers ; valeurs contestées hors ratios
2be7eef M04 : tests sécurité/contrat v1/Collector, file d'attente admin, reconstruction financière
d905d66 M04 : architecture unique, API sécurisée, synchronisation texte d'abord
```

`git fsck` est sans erreur après l'arrêt brutal de la machine. Le checkout principal est inchangé (`main` sur `b97862e`).

## 14. Bascule à faire par vous (rien n'a été fait en production)

1. Le worker est actuellement arrêté (§15). Fusionner `eco-m04` dans `main` sur le checkout principal avant de le relancer.
2. Dans `.env`, garder `BOURSAMIND_COLLECTOR_ROOT` sur `.sync4-final-20261208` et reprendre les autres variables de `.env.example`.
3. Lancer `python -m app.api.keys migrate`. La migration est additive et les clés existantes restent valides. Créer ensuite la clé admin de la console : `python -m app.api.keys create-client --name … --owner … --kind admin`. Le client de Platform peut être reclassé en `service`.
4. Relancer le worker avec `scripts/start-collector-watch.ps1` (clé Reader saisie en masqué). Au premier passage, la nouvelle version de chaîne (`m04-1`) fait retenter une fois les documents mis en quarantaine par une version précédente. Les documents publiés ne sont pas retraités.
5. Le worker reconstruit `collector_financials.sqlite` quand le corpus publié change. Pour appliquer tout de suite les corrections du §5 : `python -m app.engine.store build --root <corpus>`. La version précédente est conservée jusqu'à la fin de la reconstruction.

## 15. Limites et points ouverts

**Arrêt brutal de la machine, le 9 décembre vers 21 h 46.**
- Journal Windows : Kernel-Power 41 et événement 6008 « arrêt non prévu ». Redémarrage à 23 h 08.
- Conséquences :
  - le worker de production s'est arrêté ;
  - le premier essai du banc, avec 40 documents, a été perdu ;
  - Docker Desktop ne s'est pas relancé. Je l'ai relancé pour les tests Linux, et cela a redémarré, par leur politique de redémarrage, les six conteneurs locaux de Platform (`boursamind-frontend`, `-backend`, `-worker`, `-beat`, `-redis`, `-postgres`) qui tournaient avant l'arrêt.
- Contrôles faits en lecture seule, avec le worker arrêté :
  - catalogue de production : `quick_check` OK ; 2 480 documents publiés, 15 retirés, 5 en quarantaine ;
  - `collector_financials.sqlite` de production : `quick_check` OK ;
  - Chroma : 96 688 embeddings, une collection. L'avertissement FTS5 « malformed inverted index » est le faux positif connu : il figure déjà sur la copie prise dans la journée, et les requêtes de Chroma restent exactes ;
  - dépôt : `git fsck` sans erreur ;
  - sauvegardes : sommes SHA-256 OK.
- **À faire par vous** : relancer le worker (`scripts/start-collector-watch.ps1`), avant ou après la bascule du §14.

**Autres réserves.**

- **Matériel du VPS.** Sans GPU, la génération 9B n'est pas viable en interactif. Il faudra choisir en mission 11 entre le 4B, le mode extractif, ou une inférence distante (voir le §6).
- **Contrôle d'accès réseau.** Platform devra appeler l'API depuis un réseau déclaré interne, ou derrière un proxy TLS déclaré dans `BOURSAMIND_TRUSTED_PROXIES`. Sinon, l'API répond 403 « HTTPS requis ». C'est voulu.
- **Qualité des données.** Voir le §5 : SOTUVER 2024, 213 identités non vérifiées, 59 documents non attribués, 23 états illisibles.
- **Recherche interlangue.** Une question en anglais sur un passage purement français peut aboutir à une abstention (`en-doc-2`). L'abstention est justifiée et rien n'est inventé.
- **Mesures de performance.** Elles ont été prises sur ce portable, avec GPU. Elles devront être refaites sur le VPS en mission 17, avec le même banc : `python -m app.benchmark run`.

## 16. Verdict

**PASS**, avec les réserves du §15.

- Une seule architecture.
- Un seul système d'authentification, sécurisé et testé.
- Un contrat d'API publié et vérifié par les tests.
- Une couverture financière nettement étendue, sans valeur inventée ; les valeurs contestées sont marquées et exclues des calculs.
- Les deux abstentions sont corrigées : 53/54 sur un banc étendu à 54 questions.
- Collector est consommé en texte d'abord, ce qui a été éprouvé contre un vrai Collector.
- `/control` fonctionne.
- Les latences ont été mesurées pendant un import.
- L'image Linux passe les tests.

Aucune action de production n'a été faite. Le choix du mode de génération pour un VPS sans GPU revient à la mission 11.

La mission 05 n'est pas commencée ; elle attend votre validation.
