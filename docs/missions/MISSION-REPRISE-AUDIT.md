# MISSION REPRISE — Audit réel BoursaMind AI, VPS et SYNC.4

Date : 8 décembre 2026, 22 h 40 (Africa/Tunis). Audit en lecture seule : aucun fichier serveur modifié, aucun service redémarré, aucun déploiement, aucun secret lu ni affiché (seuls les **noms** des variables d'environnement ont été listés).

## 1. Verdict SYNC.4

**PARTIAL — confirmé.** L'import tourne et progresse sans erreur, mais il n'en est qu'à **110/2 440 (4,5 %)**. Au rythme actuel il reste environ **30 heures** (estimation, détail au §4). Le goulot n'est pas le tunnel : **92 % du temps est passé dans des embeddings calculés sur CPU**, parce que l'installation locale d'Ollama est incomplète (le moteur CUDA manque).

## 2. État réel du projet (vérifié)

| Indicateur | Rapport Codex | Mesuré | Méthode |
|---|---|---|---|
| Documents inventoriés | 2 440 | **2 440** | `collector_inventory` |
| Techniquement admissibles | 2 378 | **2 378** | règles de `collector_sync.py` réappliquées à l'inventaire |
| Contenus uniques / copies exactes | 2 234 / 144 | **2 234 / 144** | SHA-256 |
| Isolés | 62 (46 XLSX, 15 extractions KO, 6 > 20 Mio) | **62 (46 / 15 / 6)** | idem |
| Curseur Collector | 42 973 | **42 973** (local) | `collector_checkpoint` |
| Checkpoint reconcile | 30 (addendum) | **110**, `completed=0` | `collector_reconcile_state` |
| Publiés | 29 (addendum) | **106** | `collector_documents` |
| Isolés au checkpoint | 1 | **3** (`quarantined:extraction_failed`) | idem |
| Pas encore traités | — | **2 331** (statut `withdrawn`, voir §5) | idem |
| Intégrité du catalogue SYNC.4 | ok | **ok** | `PRAGMA integrity_check` |
| Empreintes historiques | 14/14 | **14/14** | SHA-256 recalculés |
| Chunks historiques | 1 170 | **1 170** | `chroma.sqlite3` |
| Observations / VERIFIED | 913 / 114 | inchangées par construction (`financial.db` et les PDF sources ont la même empreinte que le manifeste) | pas de nouvelle extraction lancée |
| Tests | 155 ok, 3 ignorés | **155 ok, 3 ignorés, 2 sous-tests ok** (103 s) | pytest ; nécessite `PYTHONPATH=src;.` |

### Processus locaux actifs

- Le watch final tourne : parent 23536, worker 10124, intervalle 60 s, lots de 5. Dernier commit à 22 h 27 ; au relevé, il traite un PDF de 200 pages et 655 chunks.
- Télémétrie sur 66 min : 954 événements, **0 erreur, 0 retry**, 2 503 embeddings, 17 lots commités.
- **3 processus `ssh -L` tournent**, mais un seul tient le port 18481 (PID 38360). Les deux autres (PID 38884, 14940) sont des restes de reconnexions.
- Collector via le tunnel : `GET /health` répond 200 en 0,13 s. Les routes de données exigent `X-API-Key` (401 sans clé, comportement attendu).

## 3. État réel du VPS (57.129.153.191)

### Ressources

- **CPU** : 6 vCPU KVM « Intel Core (Haswell, no TSX) », 1 thread par cœur, AVX2 présent, pas d'AVX-512 ni AVX-VNNI.
- **RAM** : 11 Gio au total, environ 3,4 Gio utilisés, 8 Gio disponibles (cache compris). **Pas de swap.** Mémoire engagée (`sar %commit`) : environ 79 %.
- **GPU** : aucun (seulement un adaptateur VGA émulé Cirrus).
- **Disque** : 96 Go, 55 Go utilisés, **41 Go libres**. Docker peut récupérer 4,3 Go de cache de build.
- **Charge** : load average 0,14–0,22, CPU inactif à environ 96 %. Uptime 87 jours. Ubuntu 26.04, noyau 7.0.

### Conteneurs Docker

| Pile | Conteneurs | Réseau | Exposition |
|---|---|---|---|
| **Collector Pro** | api (healthy, limites 384 Mio / 0,5 CPU), worker (1,5 Gio), extractor (768 Mio, image `xlsx-43d0791`), db Postgres 17 (healthy, 768 Mio / 0,75 CPU) | `collector-pro_default` 172.20.0.0/16 | `127.0.0.1:18481 → api:8000` uniquement |
| BillionMail | core, postfix, dovecot, rspamd, roundcube, pgsql, redis | `billionmail_default` | ports mail publics : 25, 110, 143, 465, 587, 993, 995, 8080, 41443 |

Consommation réelle de Collector Pro : environ 650 Mio de RAM et moins de 1 % de CPU au total.

### Services systemd (hors Docker) : BoursaMind Platform

Tous ces services tournent sous l'utilisateur `www`, depuis `/www/wwwroot/BoursaMind-V2/` (environnement aaPanel/BT-Panel).

- `boursamind-backend` : FastAPI sur 127.0.0.1:8000, 220 Mio de RAM, dépend de Redis. Charge deux fichiers d'environnement : `/etc/boursamind/backend.env` et `/etc/boursamind-admin-nvidia-20261119.env`.
- `boursamind-celery-crawl` et `boursamind-celery-scheduler` : workers Celery. **La Platform contient donc sa propre file de crawl.**
- `boursamind-rag` : FastAPI sur 127.0.0.1:8002, code daté du 2 novembre, 1,4 Mo. Il s'agit d'**un autre service RAG que ce dépôt** : Postgres et Alembic, multi-tenant, fournisseurs LLM et embeddings configurables (OpenAI prévu), et connecteurs externes INS, GDELT et Meta Graph.
- Hôte : PostgreSQL sur 127.0.0.1:5432, MySQL (écoute sur toutes les interfaces, filtré par UFW), Redis sur 127.0.0.1:6379, nginx sur les ports 80, 443 et 888 (phpMyAdmin), BT-Panel sur 22299.

### Timers d'intégration Collector → Platform

Ces scripts sont dans `/usr/local/lib/boursamind-collector/`, appartiennent à root et ne sont **pas versionnés** (on y trouve des fichiers `.bak` horodatés).

| Timer | Rôle | Dernier résultat |
|---|---|---|
| `bvmt-discover` | met en file le dernier bulletin BVMT dans Collector | ok |
| `bvmt-index` (toutes les heures) | indices BVMT de Collector vers le backend | **échec, exit 1, à 21 h 15 UTC aujourd'hui** (journal illisible sans sudo) |
| `biat-fundamentals` | comptes consolidés BIAT vers le backend | ok |
| `bank-profiles` | chiffres clés BNA et STB vers le backend | ok |
| `bank-rag-references` | notices BNA et STB vers **BoursaMind-RAG (:8002)** | ok |
| `issuer-profiles --apply` | chiffres clés des émetteurs vers le backend | ok |

### Autres constats VPS

- `/home/ubuntu/boursamind-qwen9b-canary` : **10 Go** pour un essai Ollama + Qwen 9B du 19 novembre. Ollama n'y tourne pas.
- Le conteneur Collector API et la Platform (fichier d'environnement « admin-nvidia ») déclarent une variable `NVIDIA_API_KEY`, et Collector expose `POST /api/chat`. Il s'agit d'**un service d'IA externe** : à confirmer au regard de la règle « aucun service AI payant sans autorisation ».
- **Pare-feu (UFW)** : les ports **5432/tcp et 5432/udp sont ouverts à tous**. Le Postgres de l'hôte n'écoute aujourd'hui que sur 127.0.0.1, donc rien n'est exposé, mais la règle est un piège. Sont aussi ouverts au public : FTP 20/21 avec la plage passive 39000–40000, BT-Panel sur 22299 et phpMyAdmin sur 888.

## 4. Watch et lenteur : cause racine

1. **Ollama tourne sur CPU parce que son installation est incomplète.** Le journal `upgrade.log` du 5 décembre s'arrête à 00 h 10 min 04 s sur l'écriture de `lib/ollama/cuda_v12/ggml-cuda.dll`. Ce fichier est absent, et à sa place se trouve un fichier d'installation orphelin `is-XLJCLSMPSQ.tmp` de 473 Mo. Depuis, chaque démarrage d'Ollama détecte `library=cpu`, `total_vram=0 B`. `ollama ps` affiche `qwen3-embedding:0.6b 100% CPU`. Le pilote NVIDIA (610.74) et la RTX 5050 (8 Gio) sont pourtant fonctionnels : `nvidia-smi` répond, GPU à 0 %.
2. **Le temps se répartit à 92 % sur les embeddings** et à 8 % sur le réseau, l'extraction et SQLite. Débit mesuré : 2 503 chunks en 66 min, soit environ 0,63 chunk/s. Un seul PDF de 274 chunks a pris 12,5 min.
3. **Le pipeline est strictement séquentiel** : téléchargement, nettoyage puis embedding, document par document, avec un seul worker. Le téléchargement du lot suivant n'est pas recouvert par l'embedding en cours.
4. **Aucune priorisation** : l'inventaire est parcouru dans l'ordre des UUID. Les états financiers bancaires utiles (BIAT, Attijari, UBCI, STB, UIB) passent quand leur tour arrive. L'option `--document` existe mais n'est pas utilisée par le watch.
5. Le tunnel SSH **n'est pas** le goulot de débit, mais c'est un point de rupture : les coupures `WinError 10061` déjà observées, les trois processus `ssh` concurrents, et une dépendance à un PC allumé et à une session ouverte.

**Projection** (estimation, pas une mesure) : il reste environ 2 330 documents à environ 29 chunks en moyenne, soit environ 68 000 chunks. À 0,63 chunk/s, cela fait environ 30 h sur CPU. Une fois CUDA réparé, un modèle de 0,6 B sur RTX 5050 devrait ramener ce temps à moins d'une heure. Ce chiffre est à mesurer avant d'être annoncé.

## 5. Architecture actuelle

```
PC local (Windows)                          VPS OVH
┌──────────────────────────────┐   ssh -L   ┌──────────────────────────────────────┐
│ boursamindAI (ce dépôt)      │◀──────────▶│ Collector Pro (Docker, 127.0.0.1:18481)│
│  watch collector_sync        │  18481     │  api · worker · extractor · Postgres  │
│  SQLite catalog + ChromaDB   │            │  + /api/chat (NVIDIA)                 │
│  Ollama (CPU!) qwen3-emb/9B  │            ├──────────────────────────────────────┤
│  FastAPI financier (local)   │            │ Platform (systemd, /www/wwwroot)     │
└──────────────────────────────┘            │  backend :8000 · Celery crawl/sched   │
   aucun lien avec la Platform              │  BoursaMind-RAG :8002 (autre code)    │
                                            │  6 timers /usr/local/lib/... (non     │
                                            │  versionnés) Collector → backend/RAG  │
                                            └──────────────────────────────────────┘
```

## 6. Forces et faiblesses

**Forces**

- Connecteur SYNC.4 solide : lots atomiques, checkpoint persistant, chunks adressés par contenu (le staging est réutilisé), contrôles SHA-256, de version et de cohérence du texte, quarantaine sans blocage, télémétrie structurée.
- Moteur financier déterministe avec preuves et citations. 155 tests passent.
- Données historiques intactes (14/14 empreintes).
- Collector Pro est propre côté infrastructure : réseau privé, limites mémoire et CPU, healthchecks, exposition limitée à la boucle locale.
- Le VPS a de la marge en CPU (environ 96 % inactif) et assez de disque pour un service léger.

**Faiblesses**

1. **Trois intelligences concurrentes** : ce dépôt, `BoursaMind-RAG` sur le VPS (:8002, autre code, avec des collecteurs externes GDELT, Meta et INS, contraires à la règle « aucun scraping dans l'IA »), et `/api/chat` dans Collector. Un quatrième dossier, `workspace/BoursaMind-RAG`, est l'ancêtre local de `app/rag_backend`.
2. **Responsabilités qui se chevauchent** : la Platform possède un worker Celery de crawl, et les scripts `/usr/local/lib/boursamind-collector` font de l'intégration de données hors de tout dépôt. L'un d'eux échoue aujourd'hui.
3. **Ce dépôt n'est pas sous git.** Il contient 40 dossiers `.mission*`, `.sync4-pytest-*` et `.rag-sync*` de traces, 4 environnements Python (`.venv`, `.venv313`, `.sync4-venv312`, `.mission104-real-20261207/venv`), et le worker utilise un interpréteur d'un autre workspace. `src/boursamind_ai/` contient **5 modules qui divergent** de leurs homonymes dans `app/`, et les tests en dépendent.
4. Le statut `withdrawn` sert aussi pour « pas encore traité » (2 331 lignes), ce qui rend le monitoring trompeur.
5. `collector_sync_status.last_success` est figé à 15 h 16 alors que le reconcile commite : la supervision ne reflète pas l'activité réelle.
6. Le VPS manque de RAM pour l'inférence (11 Gio sans swap, partagés avec le mail, deux Postgres, MySQL et la Platform).

## 7. Blocages techniques

| # | Blocage | Impact | Levée |
|---|---|---|---|
| B1 | `ggml-cuda.dll` manquant dans Ollama | import environ 30× plus lent | réinstaller Ollama sur le PC (action locale, hors VPS) |
| B2 | dépendance au tunnel SSH et au PC allumé | pas de service 24h/24 | héberger la consommation des données sur le VPS |
| B3 | VPS sans GPU, 11 Gio de RAM | Qwen 9B infaisable sur le VPS | architecture hybride (§8) ou montée de gamme (décision budgétaire) |
| B4 | corpus bancaire non priorisé | pas de comparaison multi-banques ni de ratios | ordonnancement par priorité dans le reconcile |
| B5 | trois services d'IA concurrents | architecture non unique | décider lequel survit (§8) |

## 8. Architecture cible recommandée

**Principe : BoursaMind AI devient un service du VPS, à côté de Collector Pro. La phase coûteuse (l'embedding initial de masse) se fait une seule fois sur le GPU local. Le PC n'est plus jamais sur le chemin critique.**

```
VPS
┌─ collector-pro_default (réseau Docker) ───────────────────────────────┐
│  Collector Pro api:8000 ◀── HTTP interne + X-API-Key ── boursamind-ai │
│                                                       │ FastAPI :8003 │
│                                                       │ sync worker   │
│                                                       │ SQLite+Chroma │
│                                                       │ Ollama CPU :  │
│                                                       │ qwen3-emb 0.6B│
└───────────────────────────────────────────────────────┴───────────────┘
Platform backend :8000 ── 127.0.0.1:8003 + clé de service ──▶ boursamind-ai
PC GPU (ponctuel) : backfill initial → artefact signé (catalogue + Chroma) → déposé sur le VPS
```

- **Consommation sans tunnel** : le conteneur `boursamind-ai` rejoint `collector-pro_default` et appelle `http://api:8000`. Plus de SSH pour les échanges permanents. Le watch tourne en service Docker `restart=unless-stopped`.
- **Embeddings** : même modèle `qwen3-embedding:0.6b` (dimension 1 024) au PC et au VPS, donc des vecteurs compatibles. Le VPS ne calcule que l'incrémental (nouveaux documents Collector) et l'embedding des questions (un texte, latence faible attendue sur 6 vCPU AVX2, **à mesurer**). Prévoir environ 1,5 Gio de RAM avec une limite Docker.
- **Backfill** : sur le PC après réparation de CUDA, puis transfert unique de l'artefact (catalogue SQLite + Chroma) vérifié par SHA-256 et `integrity_check`. Le signature/curseur du reconcile permet au VPS de reprendre à 42 973 sans retraitement.
- **Génération (Qwen)** : le 9B n'est pas viable sur ce VPS (environ 6,6 Gio pour le modèle seul, pas de swap, risque d'OOM pour la messagerie et Collector). Deux options, à arbitrer :
  - **(a) recommandée pour démarrer** : le VPS répond 24h/24 avec le moteur financier déterministe, la recherche et des réponses extractives citées (`documentary_context`), plus un petit modèle CPU (classe 1,7 B à 4 B, q4) pour la reformulation, **à évaluer en qualité et en latence** ;
  - **(b)** une montée de gamme du VPS (RAM supérieure ou GPU) pour le 9B. C'est un coût, donc une décision du propriétaire.
- **Platform** : consomme BoursaMind AI en local avec une clé de service. Elle ne crawle plus et n'intègre plus Collector elle-même : les timers `/usr/local/lib/boursamind-collector` seront remplacés par des appels à l'API de BoursaMind AI ou de Collector, après inventaire de leurs usages.
- **`BoursaMind-RAG` (:8002)** : à retirer après une migration de ses usages (il est notamment appelé par `bank-rag-references`). Ses collecteurs GDELT, Meta et INS relèvent de Collector Pro s'ils sont encore nécessaires.

## 9. Plan des prochaines missions

1. **M1 — Réparer le GPU local** (PC uniquement) : sauvegarder la liste des modèles, réinstaller Ollama, vérifier `inference compute library=cuda`, mesurer les chunks/s. Le watch reprend seul à son checkpoint.
2. **M2 — Nettoyer et versionner le dépôt** : `git init` avec une sauvegarde préalable ; archiver les dossiers de traces `.mission*`, `.sync4-*` et `.rag-sync*` hors du dépôt ; fusionner `src/boursamind_ai` dans `app/` ; garder un seul environnement Python avec un lockfile ; corriger le statut `withdrawn` et `last_success`.
3. **M3 — Prioriser et finir le backfill** : ordre de priorité (états financiers bancaires d'abord) dans le reconcile, recouvrement du téléchargement et de l'embedding, puis finir les 2 440 documents. Rejouer les validations Qwen multi-banques et les nouvelles observations structurées.
4. **M4 — Conteneuriser BoursaMind AI** : Dockerfile, healthcheck, limites mémoire et CPU, configuration par variables d'environnement, aucun secret dans l'image. Mesurer sur le VPS la latence d'embedding CPU et le petit modèle de génération (option a).
5. **M5 — Déploiement sur le VPS** (avec validation et sauvegarde préalables) : sur le réseau `collector-pro_default`, avec transfert vérifié de l'artefact de backfill. Le PC est désactivé du chemin critique et les tunnels SSH sont fermés.
6. **M6 — Unification** : brancher la Platform sur BoursaMind AI ; migrer puis retirer `BoursaMind-RAG :8002`, le crawl Celery et les timers non versionnés ; statuer sur `NVIDIA_API_KEY` et `/api/chat`.
7. **Hors mission, à signaler au propriétaire du VPS** : règles UFW 5432, FTP, 22299 et 888 ; les 10 Go du canari Qwen ; les 4,3 Go de cache de build Docker.

## 10. Limites de l'audit

- Sans sudo : journaux systemd non lus (cause exacte de l'échec de `bvmt-index` inconnue), `/opt/collector-pro` non lisible (le code de Collector n'a pas été audité, seuls ses conteneurs et son API l'ont été).
- Le curseur distant de Collector n'a pas été recontrôlé : la clé Reader n'existe que dans l'environnement du worker et n'a volontairement pas été extraite.
- Les observations financières (913 / 114) n'ont pas été recalculées. Leur stabilité est déduite des empreintes inchangées des sources et de `financial.db`.
