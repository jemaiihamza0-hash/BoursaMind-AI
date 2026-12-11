# ECOSYSTEM — MISSION 02 : comparaison Local / GitHub / VPS

Date : 2026-12-09. Audit en lecture seule, qui reprend ECOSYSTEM-MISSION-01-LOCAL-AUDIT.md (PASS, validée). Version finale, qui intègre les lectures sudo que vous avez autorisées.

## Conditions et méthode

Conditions respectées :
- aucun code modifié, aucun push, aucun déploiement ;
- aucun service arrêté ni redémarré ;
- aucune suppression, aucune modification de permission, de configuration ou de donnée ;
- le worker de BoursaMind AI n'a pas été interrompu.

Secrets : aucune valeur n'a été lue ni affichée. Seuls les **noms** des variables ont été extraits (fichiers env, `docker inspect`), et l'URL de l'ancien RAG est réduite à hôte et port.

Écritures : ce rapport, et la mise en cohérence du rapport de mission 01 avec le plan officiel.

Méthode :

| Cible | Opérations |
|---|---|
| **GitHub** | `git ls-remote` ; clones sans checkout dans un répertoire temporaire (dépôts locaux non touchés) ; comparaison de commits, d'arbres et de blobs |
| **VPS sans privilège** | `systemctl`, `ss`, `ps`, `curl` sur 127.0.0.1, `openssl s_client` ; empreintes SHA-256 des 4 542 fichiers de la release active de Platform |
| **VPS avec `sudo -n`** (autorisé le 09/12) | `docker ps`, `images`, `volume`, `network`, `inspect` (sans `Env`), `docker cp` des répertoires `app/` des trois conteneurs Collector vers le poste ; `ls`/`tar` de `/opt/collector-pro` (sans `.env`) ; requêtes `psql` d'agrégats (tailles, comptes, `alembic_version`), sans données personnelles ; vhosts nginx ; `journalctl` ; `ufw` ; crontabs |
| **Code exécuté** | Chaque fichier comparé par blob Git à tout l'historique GitHub et au candidat local |
| **Archive de design** | Contenu de `to_send.rar` listé sans extraction |

L'écart `sudo -n ufw status` de la première passe a été validé par vous comme lecture seule.

## 1. Identification des versions

### 1.1 Collector Pro

| Environnement | Version | Preuve |
|---|---|---|
| **Local (candidat)** | `workspace\Collector-Pro`, branche `codex/m03-extraction-quality`, `a4ff8dc` (2026-12-09) | 1 commit au-dessus de `main` `cc3177a`, 0 en retard |
| **GitHub** | `jemaiihamza0-hash/Collector-Pro`, `main` = `cc3177a` (2026-11-23), 9 branches, CI `tests.yml` | clone |
| **VPS** | Pile Docker `collector-pro` dans `/opt/collector-pro`, **non versionnée** (pas de `.git`). Compose composé de 7 fichiers : `compose.yaml`, `compose.production.yaml`, `compose.ocr.yaml`, `compose.bvmt.yaml`, `sites-ui-20261115/compose.sites.yaml`, `overview-20261115/compose.overview.yaml`, `chat-20261115/compose.chat.yaml` | `docker inspect` (labels compose) |

Conteneurs Collector :

| Conteneur | Image (construite le) | Démarré | Limites | Code monté par-dessus l'image (bind, ro) |
|---|---|---|---|---|
| `api` (healthy) | `collector-pro-api:latest` (14/11) | 16/11 | 384 Mio, 0,5 CPU | `chat-20261115/app/api.py` et `static/*`, `sites-ui-20261115/app/models.py` et `repository.py`, `bvmt-patch/adapters.py` |
| `worker` | `collector-pro-worker:latest` (14/11) | 23/11 | 1,5 Gio, 1 CPU | `sites-ui-20261115/app/models.py` et `worker.py`, `releases/worker-9e7349f/app/repository.py` et `spider.py`, `bvmt-patch/adapters.py` |
| `extractor` | `collector-pro-extractor:xlsx-43d0791` (23/11) | 23/11 | 768 Mio, 0,75 CPU | aucun |
| `db` (healthy) | `postgres:17-bookworm` (PG 17.12) | 14/11 | 768 Mio, 0,75 CPU | volume `collector-pro_postgres` |
| `init-db` | `collector-pro-init-db:latest` | sorti (0) | — | — |
| `certbot-20261114` | `certbot/certbot` | sorti (0) | — | `letsencrypt`, `collector-acme` |

Code réellement exécuté (fichiers extraits des conteneurs, comparés blob par blob) :

| Rôle | Fichiers identiques au candidat local `a4ff8dc` | Autres fichiers |
|---|---|---|
| `api` | 14 sur 19, dont `api.py` (avec le chat NVIDIA), `models.py`, `static/*`, `adapters`, `scheduler`, `storage` | `config.py` = GitHub `main` ; `repository.py`, `spider.py`, `extract.py`, `worker.py` = versions plus anciennes de l'historique GitHub (`9e7349f`, `6bc62dc`, `81e3e48`) |
| `worker` | 13 sur 19, dont **`worker.py`, `repository.py`, `spider.py`, `adapters`, `models.py`** (les fichiers qu'il exécute) | `config.py` = `main` ; `api.py` et `static` anciens, sans effet pour ce rôle |
| `extractor` | 7 sur 20, dont `xlsx.py` | **`extract.py` est hors Git** : c'est `main` plus un OCR basique (Tesseract `fra+eng+ara`, abandon au-delà de 20 pages vides, statut `ocr_review`). Les autres fichiers datent de l'instantané `81e3e48`. |

**Conclusion pour Collector :**
- **Le candidat local `a4ff8dc` couvre et dépasse le code de production.** La seule logique propre au VPS, l'OCR basique de l'extracteur, est remplacée par l'OCR budgété du candidat, qui sait relire les statuts `needs_ocr` et `ocr_review`.
- **Configuration propre au VPS, à porter** :
  - limites mémoire et CPU ;
  - port `127.0.0.1:18481` ;
  - `CRAWL_CONCURRENCY=1` ;
  - `OCR_ENABLED=true` ;
  - `BVMT_SCHEDULE_SOURCE_ID` vide (collecte planifiée interne désactivée : c'est le timer `bvmt-discover` qui alimente la file) ;
  - `FORWARDED_ALLOW_IPS` ;
  - fichier `.env.nvidia` pour le chat.
- **Branches GitHub non fusionnées à évaluer en mission 03** :
  - `claude/redirect-and-integrity` (`c21b9f3`, redirections et 122 lignes de tests) ;
  - `claude/bvmt-bulletin-adapter` (`7629842`, adaptateur de bulletin BVMT).

  Le fichier `bvmt-patch/repository.py` du VPS n'est plus monté : `compose.sites` le remplace.

### 1.2 BoursaMind AI

| Environnement | Version |
|---|---|
| **Local** | `Desktop\boursamindAI`, `main`, `b97862e`. Worker de synchronisation actif, curseur 44 777 = dernier changement Collector (**à jour**). |
| **GitHub** | Aucun dépôt. **Décision du 09/12 : nouveau dépôt privé `boursamind-ai`, indépendant de BoursaMind-RAG** (création et publication en mission 07). |
| **VPS** | Absent (aucun service, aucun conteneur, pas d'Ollama). |

### 1.3 Ancien BoursaMind-RAG (distinct de BoursaMind AI)

| Environnement | Version |
|---|---|
| Local | `D:\BoursaMind\BoursaMind-RAG` (copie, avec `.env` réels non lus) |
| GitHub | `jemaiihamza0-hash/BoursaMind-RAG`, `main` = `1c516fa` (2026-11-23). **À archiver après la migration** (votre décision). |
| **VPS (actif)** | systemd `boursamind-rag`, `127.0.0.1:8002`, code du dossier `BoursaMind-RAG/` de la release Platform `2014fcf`, avec `orchestrator.py` modifié le 16 novembre (blob présent dans l'historique). Base `boursamind_rag` (22 Mo, Alembic `0008_remove_weather_events`) : 416 documents, 598 chunks, 543 jobs, 89 événements d'usage, 1 tenant, 1 clé API. |

Comparaison des 103 fichiers du VPS :
- avec GitHub `main` : 88 identiques ;
- avec `D:` : 78 identiques.

**Exposé publiquement** : le vhost `rag.boursamind.com` écoute sur le port 80, sans TLS, et redirige vers `:8002`. Le nom DNS ne résout pas, mais une requête sur l'IP publique avec cet en-tête `Host` renvoie **200** sur `/v1/health` (vérifié depuis le poste).

### 1.4 BoursaMind Platform

| Environnement | Version | Preuve |
|---|---|---|
| **Local (candidat)** | `workspace\BoursaMind\BoursaMind`, `e427e75` (2026-12-02), **parent direct de GitHub `main` `5f78f1f`**, plus 3 fichiers modifiés et 6 éléments non suivis | `git` |
| **GitHub** | `jemaiihamza0-hash/BoursaMind`, `main` = `5f78f1f` (2026-11-23), 39 branches, CI complète et `release-images.yml` (GHCR) | clone |
| **VPS** | Release `2014fcf` (2026-11-02, PR #19), en natif (systemd et venvs) sous `/www/wwwroot/BoursaMind-V2`, avec retour arrière `a2d5f81`. **33 commits de `main` non déployés.** | `RELEASE_SHA`, `SOURCE_PROVENANCE`, `release-manifest.json` |

Modifications manuelles sur le VPS (empreintes de 4 542 fichiers, comparées au commit `2014fcf`) :
- **1 490 fichiers identiques au commit.**
- **14 fichiers modifiés à la main** entre le 16 et le 23 novembre :
  - 7 correspondent à des blobs GitHub ultérieurs : graphiques (`charts`, `chart`, `chart_service`, `indicators`), parsers BVMT (`bulletin`, `financials`), RAG `orchestrator` ;
  - **7 sont hors Git** : `admin_console.py`, `config.py`, `schemas/ai_settings.py`, `chat_service.py`, `fundamentals_service.py`, `scoring_service.py`, `site_settings_service.py`.
- **1 fichier ajouté hors Git** : `services/rag_response_generation.py` (réponses LLM NVIDIA), activé par le drop-in `boursamind-backend.service.d/90-admin-nvidia-20261119.conf` et `/etc/boursamind-admin-nvidia-20261119.env`.
- **`frontend/dist` reconstruit et retouché sur place** (26 novembre) :
  - 2 470 fichiers dont de nombreuses copies suffixées ;
  - `dist.backup-*` ;
  - 7 `index.before-*.html` ;
  - droits **777/666**.

  Il ne correspond à aucun commit. Les sources `frontend/src` restent celles de `2014fcf`.
- `D:\BoursaMind` (`88dec90`) contient 3 des 7 fichiers hors Git à l'identique et 4 versions proches.

Base `bvmt_copilot` (Postgres 18.0 aaPanel, 37 Mo) :
- Alembic **`0081`**, 124 tables, extension `vector` 0.8.1, **aucune dérive de schéma constatée** (les tables de graphiques datent des migrations 0036 et 0038) ;
- données métier réelles :

| Donnée | Volume |
|---|---|
| Utilisateurs | 5 |
| Rôles | 4 |
| Abonnements | 2 (3 demandes, 3 plans) |
| Comptes de paper trading | 4 (1 ordre) |
| Positions | 1 |
| Watchlist | 1 |
| Conversations / messages | 12 / 40 |
| Tickets de support | 1 |
| Secret chiffré | 1 |
| Dessins de graphiques | 8 |
| Indicateurs financiers | 3 202 |
| Cours | 2 084 |
| Valeurs d'indices | 1 725 |
| Chiffres de documents | 1 890 |
| Publications | 669 |
| Scores de sociétés | 290 |
| Sociétés | 78 |
| Jetons de rafraîchissement | 759 |
| Journaux d'audit | 147 |

## 2. Tableaux comparatifs par projet

### Collector Pro

| Fonctionnalité | Local `a4ff8dc` | GitHub `main` | VPS | Risque | Action | Mission |
|---|---|---|---|---|---|---|
| API lecteur (`documents`, `text`, `file`, `changes`) | oui | oui | oui ; 2 475 documents, 22 372 versions, `changes` 44 779, `sync_clock` = 44 777 | Aucun (schéma identique) | Conserver | 10 |
| Extraction | OCR budgété, arabe, ordre logique, requeue | basique | OCR basique hors Git (≤ 20 pages), statuts `done` 22 209, `needs_ocr` 82, `ocr_review` 42, `empty` 31, `failed` 2, `unsupported` 5 | — | Déployer le candidat, puis requeue des 124 documents | 03, 10 |
| Interfaces « sites », « overview », chat | dans le candidat | partiel | montées par fichiers sur le VPS | Retour arrière par bind mount, fragile | Image unique versionnée | 03, 09 |
| `POST /api/chat` (NVIDIA, `.env.nvidia`) | présent | présent | actif | IA externe dans Collector | Retirer | 03 |
| Redirections HTTP et adaptateur de bulletin | non | branches | non | Faible | Évaluer | 03 |
| Overlay de production (limites, port, `CRAWL_CONCURRENCY`, `OCR_ENABLED`, `FORWARDED_ALLOW_IPS`) | non (seulement dans `D:`) | non | oui | Configuration perdue si on part de `compose.yaml` | Versionner | 03 |
| Certificat `collector.boursamind.com` | — | — | conteneur certbot, plus `/etc/cron.d/collector-pro-cert-renew` | Non versionné | Documenter, versionner | 09, 16 |
| Publication | — | — | `https://collector.boursamind.com`, sans clé → **401** | Correct, mais l'interface d'administration est publique (clé ou cookie) | Restreindre (IP ou VPN), décision mission 16 | 16 |

### BoursaMind AI et ancien BoursaMind-RAG

| Fonctionnalité | AI local | GitHub | VPS | Risque | Action | Mission |
|---|---|---|---|---|---|---|
| Synchronisation Collector, ChromaDB, Qwen, moteur financier M03 | oui | aucun → `boursamind-ai` (privé) | absent | Code sur un seul poste | Créer `boursamind-ai` | 04, 07 |
| Ancien RAG (`/v1/*`, pgvector, OpenAI, INS/GDELT/Meta/Open-Meteo) | — | `BoursaMind-RAG` (à archiver) | **actif**, appelé par Platform (`/v1/status` à chaque tick du scheduler) et par le script `bank-rag` | Coupure prématurée = Platform cassée | Remplacer, puis retirer | 13, 15 |
| Contenu de l'ancien RAG (416 documents, 598 chunks) | — | — | `boursamind_rag` | Documents d'origine Collector (notices BNA et STB) ; à recouper | Sauvegarder ; l'AI couvre le corpus Collector | 08, 14 |

### Platform

| Fonctionnalité | Local `e427e75` (+ non commité) | GitHub `main` | VPS `2014fcf` + correctifs | Risque | Action | Mission |
|---|---|---|---|---|---|---|
| Authentification, comptes, rôles, abonnements sans paiement, support | oui | oui | oui (5 utilisateurs, 2 abonnements) | 9 migrations d'écart | Migrer | 12, 14 |
| Portefeuille, paper trading, watchlist | oui (`workspace/`) | oui | oui (4 comptes papier, 1 position) | Interface réorganisée | Valider | 05, 06 |
| Graphiques avancés (0083-0085), stratégies (0087), accès clients (0086) | **seulement en local** | non | non (graphiques partiellement patchés) | Non publié | Conserver, publier | 05, 07 |
| **Administration avancée** (10 pages et routes `admin_operations`, `users`, `system`, `pages`) | **supprimée** | oui | **en service** | **Perte de fonctions** | Arbitrage page par page | **05** |
| Collecte interne (Celery `crawl` et `scheduler`, minuterie `source-scheduler`) | supprimée | présente | active mais **à vide** (`considered=0 dispatched=0` à chaque tick) | Aucune perte | Retirer | 05, 15 |
| IA embarquée (moteur `/v1`, OpenAI, pgvector) | présente | présente | active (`OPENAI_API_KEY`, `RAG_MODE`) | Contraire à la cible | Migrer vers l'AI | 05 |
| Moteur de réponse NVIDIA et administration IA | seulement dans `D:` (non suivi) | non | **actif, hors Git** | Fonction sans source | Décider : abandon au profit de l'AI | 05 |
| Correctifs à chaud (scoring, fondamentaux, `site_settings`, chat, configuration) | différents | non | hors Git | Régression silencieuse | Différentiel fonctionnel (fichiers récupérés pour référence, hors secrets) | 05 |
| Client BoursaMind AI | non commité, inactif | non | non | — | Commiter, activer | 05, 13 |
| Ancien client RAG | présent | présent | actif → `127.0.0.1:8002` | — | Retirer après bascule | 15 |
| Tests et CI | 22 tests non suivis ; CI réduite | **complètes** | — | Gardes perdues | Restaurer depuis `main` | 05, 06 |
| Design `to_send.rar` | non suivi (non ignoré) | non | — | 49 maquettes PDF (actualités, analyses, dashboard, BoursaMind AI, notes et chatbot, scénarios, paramètres et abonnement, support, surveillance, trading virtuel, watchlist) | Garder hors Git comme référence | 05 |

Diff local contre GitHub `main` : **871 fichiers, +26 888 / −126 238 lignes**.

| Partie | Ajoutés | Supprimés | Modifiés |
|---|---|---|---|
| Backend | 15 | 270 | 69 |
| Frontend | 64 | 326 | 73 |

## 3. Fonctionnalités ajoutées et supprimées

**Ajoutées en local, absentes de GitHub et du VPS :**
- **Collector** : OCR budgété avec l'arabe, relecture des anciens statuts.
- **BoursaMind AI** : le service entier.
- **Platform** :
  - graphiques avancés, stratégies, accès clients ;
  - espace `workspace/` ;
  - pages `Opcvm` et `Surveillance` ;
  - `AdminSettingsPage`, `indicator_registry` ;
  - client BoursaMind AI.

**Supprimées en local, présentes sur GitHub et/ou le VPS :**

| Catégorie | Éléments | Avis |
|---|---|---|
| Collecte | scraping, sources, connecteurs BCT/CMF, chargeurs BVMT, `ilboursa`, SEC | Voulu ; la collecte est à vide en production |
| Administration avancée | 10 pages : AI Settings, Analytics, Companies, Company Detail, Data Control Center, Observability, Operations, Professional Assignments, Security, Support admin, Users | **À arbitrer** |
| Pages diverses | `Compare`, `DecisionRoom`/`DecisionWorkspace`, `Publications`, `Simulator`, `ChartWorkspace`, `CompanyDetails` | En partie remplacées par `workspace/`, à vérifier |
| Tests et CI | suite complète | À restaurer |

**Présentes uniquement sur le VPS :**
1. Platform : 7 fichiers backend hors Git, le moteur NVIDIA, le `dist` retouché.
2. **Scripts d'intégration** `/usr/local/lib/boursamind-collector` (root, 7 minuteries) :
   - `sync.py`, `launch.py`, `issuer_figures.py` et `issuer-sources.json` (88 Ko) sont hors Git ;
   - les 9 autres scripts existent dans le commit GitHub `3e1ee94` ;
   - `issuer-preview-*` : outil d'aperçu, `patch.py` plus `run`, qui patche `sync.py` en mode `--preview`.

   Ces scripts lisent `/opt/collector-pro/.env` et l'environnement du processus backend, puis exécutent du code Platform en tant que `www`.
3. Collector : l'OCR basique, remplacé par le candidat.
4. Configuration nginx et aaPanel (§8).

## 4. Modifications manuelles relevées sur le VPS

| Où | Quoi | Date |
|---|---|---|
| `/www/wwwroot/BoursaMind-V2/BoursaMind/backend` | 14 fichiers modifiés et 1 ajouté (NVIDIA) | 16-23/11 |
| `/www/wwwroot/BoursaMind-V2/BoursaMind/frontend` | `dist` retouché (777), sauvegardes, `index.before-*`, `scoring.before-score-proof-20261119.py`, `.admin-ai-deploy.lock` | 11-26/11 |
| `/etc/systemd/system/boursamind-backend.service.d/90-admin-nvidia-20261119.conf` | Drop-in vers un fichier env NVIDIA | 19/11 |
| `/etc/boursamind/backend.env.pre-89ab279-retry` | Copie d'un ancien fichier de secrets | 31/10 |
| `/opt/collector-pro/{chat,overview,sites-ui}-20261115`, `bvmt-patch`, `releases/worker-9e7349f` | Code Collector monté par fichier | 15-23/11 |
| `/opt/collector-pro/releases/extractor-xlsx-*` | Image extracteur reconstruite (sauvegarde `extract-original.py`) | 23/11 |
| `/opt/collector-pro/app` (777), `compose.yaml` et `compose.production.yaml` (666) | Permissions larges | 06-14/11 |
| `/opt/collector-pro/backups` (1,2 Mo) | Sauvegardes ponctuelles de scripts et un dump `pre-sites-20261115T100856Z.dump` (avec sha256) | 15-16/11 |
| `/usr/local/lib/boursamind-collector` | Scripts non versionnés, 7 `.bak-*`, `issuer-preview-*` | 15-26/11 |
| Unités `boursamind-collector-bvmt-index.service.bak-*`, `run-p*` (2 unités transitoires en échec) | Traces d'interventions | 15/11 → |
| nginx `boursamind.com.conf` | Modifié le **09/12 à 13:29 UTC**, heure exacte de la tâche cron aaPanel de renouvellement ACME (réécriture automatique probable) ; extension `restore-public-home.conf` (26/11) | — |

## 5. Services, minuteries, cron, ports, nginx, certificats

**Services systemd BoursaMind (actifs) :**
- `boursamind-backend` (`:8000`) ;
- `boursamind-rag` (`:8002`) ;
- `boursamind-celery-crawl` et `boursamind-celery-scheduler`.

**Minuteries :**

| Minuterie | Fréquence | État |
|---|---|---|
| `source-scheduler` | 1 min | OK, mais tourne **à vide** |
| `collector-bvmt-index` | toutes les heures | **En échec depuis le 08/12 à 19:17** : `invalid byte sequence for encoding "UTF8": 0x00`. Le script hors Git `sync.py` insère un octet NUL dans Postgres. 305 échecs dans le journal. |
| `collector-bvmt-discover` | 1×/jour (18:40) | OK ; met en file les PDF des émetteurs dans Collector |
| `biat-fundamentals` | quotidienne (06:45) | OK, inchangée |
| `bank-profiles` | quotidienne (06:55) | OK (STB et BNA) |
| `bank-rag-references` | quotidienne (07:05) | OK, 0 référence |
| `issuer-profiles` | quotidienne (07:25) | OK, 72 fiches validées, 0 écrite |

**Cron :**
- `/etc/cron.d/collector-pro-cert-renew` (certbot Docker, puis rechargement nginx) ;
- crontab root aaPanel : renouvellement ACME quotidien à 13:29 ;
- **redémarrage quotidien à 00:00 d'un « projet Python aaPanel » nommé `backend`**, qui pointe vers l'ancien `Project-BoursaMind-main`. Il se déclare « restarted successfully », mais aucun processus ne tourne. C'est un reliquat à retirer en mission 15.

**Ports :**

| Exposition | Ports |
|---|---|
| Publics | 22, 80, 443 ; 888 (phpMyAdmin) ; 22299 (BT-Panel) ; 8080 et 41443 (BillionMail) ; ports de messagerie (25, 110, 143, 465, 587, 993, 995) ; 3306 et 33060 (MySQL, sur `*`) |
| Locaux (127.0.0.1) | 5432 (Postgres aaPanel), 6379 (Redis), 8000, 8002, 18481 (Collector), 25432 et 26379 (Postgres et Redis de BillionMail) |

**UFW :** ouverts à tous les ports 20 et 21 (FTP), 22, 80, 443, 888, 39000-40000, 22299, **5432/tcp et 5432/udp**.

**nginx (aaPanel) :**

| Domaine | Cible |
|---|---|
| `boursamind.com` et `www` (80/443) | `dist` de la release ; `/api/` vers `:8000` (timeout 120 s, 12 Mo) |
| `api.boursamind.com` (80/443) | `:8000` (timeout 86 400 s ; `root` pointe encore vers `Project-BoursaMind-main`) |
| `collector.boursamind.com` (80 → 443) | `:18481` |
| `rag.boursamind.com` (**80 seulement**) | `:8002` |

`ai.boursamind.com` n'a pas de vhost (le certificat par défaut est servi).

**Certificats :**
- `boursamind.com` et `www` : jusqu'au 14/01/2027 ;
- `api.` : jusqu'au 27/02/2027 ;
- `collector.` : jusqu'au 12/02/2027.

**Autres services de l'hôte (hors périmètre, à préserver) :**
- BillionMail : 7 conteneurs, réseau `billionmail_default`, son propre Postgres et Redis ;
- MySQL ;
- BT-Panel ;
- fail2ban ;
- rspamd.

## 6. Préparation du remplacement

| Catégorie | Composants |
|---|---|
| **À conserver** | Volumes `collector-pro_documents` et `collector-pro_postgres` ; base `bvmt_copilot` ; `SECRETS_MASTER_KEY`, `SECRET_KEY`, mots de passe des bases ; certificats et cron de renouvellement ; vhosts nginx (à adapter) ; BillionMail, MySQL, Redis hôte |
| **À remplacer** | Images et fichiers montés de Collector → image unique `a4ff8dc` nettoyée ; Platform `2014fcf` et ses correctifs → candidat nettoyé ; ancien RAG → BoursaMind AI ; 7 scripts et minuteries d'intégration → flux Collector → AI → Platform |
| **À migrer** | Schéma `bvmt_copilot` `0081` → 9 migrations (`0082`, `data_integrations_v1`, `financial_review_status`, `collector_financial_review`, `0083` à `0087`) ; corpus AI (1,3 Go), `storage/lake` (1,9 Go), `client_api.sqlite` (PC → VPS) ; `issuer-sources.json` comme référentiel, si utile |
| **À supprimer après validation** | 15 releases anciennes (environ 9 Go) ; `Project-BoursaMind-main`, `-backup-20261015` et zip (1,6 Go) ; `boursamind-v2-venvs` ; images Collector `before-*`, `xlsx-6bc62dc`, `latest` (environ 9 Go, partiellement partagées) ; cache de build Docker (4,3 Go) ; bases `boursamind_restore_test`, `boursamind_rag_restore_test`, `*_pr7_acceptance`, `*_pr8_acceptance`, `cpcheck_*` (environ 140 Mo) ; service `boursamind-rag` et vhost `rag.` ; Celery crawl et minuterie `source-scheduler` ; drop-in et env NVIDIA ; `backend.env.pre-*` ; unités `run-p*` et `.bak` ; cluster `postgresql@18-main` en échec ; projet Python aaPanel `backend` et sa tâche cron |
| **Dépendances encore inconnues** | Usage réel de MySQL pour BoursaMind (aucun lien trouvé) ; destinataires du bucket S3 de rapports ; contenu des 2 dumps et sauvegardes `/opt/collector-pro/backups` |

## 7. Données à préserver

| Donnée | Emplacement | Format et taille | Dépendances |
|---|---|---|---|
| Documents Collector | volume `collector-pro_documents` (`/var/lib/docker/volumes/…/_data`) | **3,4 Go** : `blobs` 21 977 fichiers, `sources` 22 328 (liens physiques), `text` 22 369 | Chemins dans `versions` |
| Journal des changements et curseurs | Postgres 17 du conteneur `collector-pro-db-1`, base `collector` | **59 Mo** (volume 114 Mo) ; `changes` 44 779 lignes, `sync_clock` = 44 777 | **Curseur de l'AI = 44 777 : ne jamais réinitialiser** |
| Historique documentaire | même base | `documents` 2 475, `versions` 22 372, `jobs` 3 095, `tasks` 32 634, `sources` 494, `source_settings` 491 | — |
| Comptes, abonnements, portefeuilles, paper trading, conversations, réglages, secrets chiffrés | Postgres 18 aaPanel `/www/server/pgsql/data`, base `bvmt_copilot` | 37 Mo, Alembic 0081 (volumes : §1.4) | `SECRETS_MASTER_KEY` (1 secret chiffré) |
| Ancien RAG | base `boursamind_rag` | 22 Mo, 416 documents, 598 chunks | Clé API du tenant |
| Pièces jointes | `/var/lib/boursamind-backend/uploads` | vide | — |
| Rapports | S3 (`REPORT_ARTIFACT_S3_*` définies) | non vérifié | — |
| Corpus, ChromaDB (94 504 chunks), catalogue, observations, cache OCR | PC `.sync4-final-20261208` | 1,3 Go | Curseur Collector |
| `storage/lake`, `client_api.sqlite`, `financial.db`, `storage/documents`, `storage/releases` | PC `boursamindAI\storage` | 1,9 Go, 52 Ko, 1,2 Mo, 8,7 Mo | — |
| Modèles Ollama | PC | 639 Mo (embedding), 6,6 Go (Qwen 9B) | Dimension 1 024 |
| Secrets | `/etc/boursamind/{backend.env (62 noms), rag.env (42), database.password, redis.password}`, `/etc/boursamind-admin-nvidia-20261119.env`, `/opt/collector-pro/.env` (7 noms), `/opt/collector-pro/.env.nvidia` | — | `READER_API_KEY` et `API_KEY` partagées entre Collector, scripts et AI |
| Certificats | `/www/server/panel/vhost/cert/*`, `/opt/collector-pro/letsencrypt` | — | Cron |

Plan de sauvegarde vérifiable (mission 08) :
1. **Bases** : `pg_dump -Fc` de `collector` (par `docker exec`), de `bvmt_copilot` et de `boursamind_rag`. Restauration d'essai dans un Postgres jetable. Comparaison des comptes de lignes avec ceux de ce rapport et de `max(changes.id)`.
2. **Documents** : archive du volume `documents` qui préserve les liens physiques (`tar` ou `rsync -H`), avec manifeste SHA-256 et comptes de fichiers (21 977 / 22 328 / 22 369).
3. **Données de l'AI** : copie à froid des SQLite et de Chroma, worker arrêté par vous.
4. **Secrets** : fichiers env et `SECRETS_MASTER_KEY` dans un coffre hors VPS, jamais dans Git.
5. **Manifeste** pour chaque sauvegarde : taille, SHA-256, date, procédure de restauration testée.

## 8. Dépendances entre services (état réel)

```
Internet :443 ─► nginx aaPanel
   boursamind.com ───► dist (2014fcf + retouches)  ;  /api/ ─► :8000 Platform
   api.boursamind.com ─► :8000 Platform
   collector.boursamind.com ─► :18481 Collector api (401 sans clé)
Internet :80 ─► rag.boursamind.com (Host) ─► :8002 ancien RAG   ← exposé sans TLS
Platform :8000 ─► Postgres aaPanel bvmt_copilot, Redis, OpenAI, NVIDIA, ancien RAG :8002
Celery crawl/scheduler + source-scheduler ─► à vide (considered=0)
Minuteries root ─► https://collector.boursamind.com (X-API-Key) ─► code Platform (www) ─► bvmt_copilot / ancien RAG
Collector worker/extractor ─► Postgres collector (Docker) ; api ─► NVIDIA (chat)
BoursaMind AI (PC) ─► tunnel SSH ─► 127.0.0.1:18481
```

## 9. Risques de migration

| # | Risque | Gravité | Mitigation | Mission |
|---|---|---|---|---|
| 1 | Perte ou réinitialisation de `changes`/`sync_clock` | Critique | Dump et vérification de `max(id)` = 44 777 au moins | 08, 10, 14 |
| 2 | Administration avancée supprimée en local | Élevée | Arbitrage page par page | 05 |
| 3 | Fonctions hors Git (NVIDIA, correctifs, scripts) | Élevée | Différentiel fonctionnel ; remplacement par l'AI | 05, 13 |
| 4 | 9 migrations sur `bvmt_copilot` (précédent incident `db0081-compat`) | Élevée | Répétition sur une copie restaurée | 08, 14 |
| 5 | Passage du natif à Docker pour Platform | Moyenne | Mêmes ports 127.0.0.1, vhosts adaptés, Postgres et Redis : décision en mission 09 | 09, 12 |
| 6 | Coupure de l'ancien RAG avant la connexion à l'AI | Moyenne | Ordre : 13 avant 15 | 13, 15 |
| 7 | Mémoire du VPS (§10) | Élevée | Pas de LLM 9B ; limites Docker | 09, 11 |
| 8 | Exposition et permissions : vhost `rag.` sur le port 80, UFW 5432 et FTP, 888, 22299, MySQL sur `*`, fichiers 777, scripts root qui lisent l'environnement d'un processus, copies de secrets `.pre-*` | Élevée | Durcissement | 16 |
| 9 | Minuterie `bvmt-index` en échec (octet NUL) : indices BVMT non mis à jour depuis le 08/12 | Moyenne | Ne pas corriger sur le VPS ; le nouveau flux doit nettoyer les `\x00` | 05, 13 |
| 10 | Tâche aaPanel qui redémarre chaque jour un projet `backend` obsolète | Faible | Retrait | 15 |

## 10. Contraintes de ressources

| Ressource | Mesure (09/12/2026) |
|---|---|
| CPU | 6 vCPU Intel Haswell, **AVX2, sans AVX-512, sans GPU** |
| RAM | 11 Gio, **sans swap** ; 3,3 Gio utilisés, 8,1 Gio disponibles (dont 6,3 Gio de cache) ; mémoire engagée environ 78 à 80 % |
| Disque | 96 Go, 56 Go utilisés, **41 Go libres** |
| Docker | images 6,9 Go, volumes 3,6 Go, cache de build 4,3 Go récupérable |
| Récupérable après validation | environ 9 Go de releases, 1,6 Go de prototypes, 4,3 Go de cache, plusieurs Go d'images Collector obsolètes |

Limites mémoire actuelles : Collector 3,4 Gio au total. Platform : backend 1 Go, Celery 768 Mo ×2, ancien RAG 1 Go. Plus MySQL (620 Mo), BillionMail et Postgres aaPanel.

Besoins des nouvelles versions :

| Service | Mémoire | Stockage | Verdict |
|---|---|---|---|
| Collector `a4ff8dc` | inchangée (3,4 Gio) ; OCR borné par `OCR_BUDGET` | documents 3,4 Go et base, en croissance | Faisable |
| Platform | backend 1 Go, un seul worker Celery utile ; le retrait de crawl et de l'ancien RAG libère environ 1,7 Gio | faible | Faisable |
| BoursaMind AI sans génération (embedding `qwen3-embedding:0.6b` pour les questions et l'incrémental, recherche, moteur financier déterministe) | environ 2 à 2,5 Gio (Ollama, modèle, API, Chroma) | environ 4,5 Go (corpus 1,3, lake 1,9, modèle 0,64, divers) | **Plausible, à mesurer** en mission 11 (latence d'embedding sur CPU AVX2) |
| Qwen 3.5 9B q4 | ≥ 7 Go | 6,6 Go | **Non retenu** : avec environ 80 % de mémoire engagée et sans swap, le risque d'OOM touche la messagerie et les bases. Débit sur CPU non mesuré. |

Le rattrapage massif d'embeddings n'est pas faisable sur CPU : il faut importer le corpus déjà vectorisé (mission 14).

Option de génération à décider en missions 09 et 11, sur mesures :
- (a) réponses extractives citées, plus éventuellement un petit modèle de 1,7 à 4 B ;
- (b) génération sur une machine dédiée.

## 11. Inventaire des anciennes versions

| Emplacement | Contenu |
|---|---|
| VPS `/www/wwwroot/boursamind-v2-releases/` | 16 releases (25/10 → 02/11), dont l'active `2014fcf` et le retour arrière `a2d5f81` |
| VPS `/www/wwwroot/Project-BoursaMind-main`, `-backup-20261015-222537`, `.zip` | Prototype d'avant la V2, encore référencé par les vhosts `api.` (root) et `rag.`, et par le projet Python aaPanel |
| VPS images Docker Collector | `extractor:before-xlsx-*` / `latest` (14/11), `xlsx-6bc62dc` (23/11) |
| VPS Postgres aaPanel | 7 bases de test ou d'acceptation, plus `cpcheck_*` |
| VPS `/opt/collector-pro/releases`, `backups`, `boursamind-candidate/bulletin-layout-20261113.patch` | Historique d'interventions |
| GitHub | `BoursaMind` (39 branches), `BoursaMind-RAG` (à archiver), `Collector-Pro` (9 branches) ; `jemai7579/BoursaMind-V2` cité dans les unités systemd |
| Local | `D:\BoursaMind` (`88dec90`), `D:\test\BoursaMind`, `workspace\BoursaMind-RAG`, `D:\BoursaMind\BoursaMind-RAG` |

## 12. Travaux précis pour les missions 03, 04 et 05

**Mission 03 — Nettoyage de Collector Pro**
1. Partir de `a4ff8dc`. Il couvre le code de production ; aucune logique propre au VPS n'est à porter, hormis l'OCR, déjà remplacé.
2. Versionner l'overlay de production :
   - limites ;
   - `127.0.0.1:18481` ;
   - `CRAWL_CONCURRENCY=1` ;
   - `OCR_ENABLED` ;
   - `FORWARDED_ALLOW_IPS` ;
   - `BVMT_SCHEDULE_SOURCE_ID` vide ;
   - `tzdata`.

   Supprimer le besoin de montages par fichier : une image unique.
3. Évaluer et intégrer `c21b9f3` (redirections) et `7629842` (bulletin BVMT).
4. Retirer `/api/chat`, `NVIDIA_API_KEY` et `.env.nvidia`. Corriger les bugs 1 à 7 de la mission 01.
5. Documentation : supprimer `CODE_COMPLET.md`, mettre à jour README et `VALIDATION.md`. Préparer le requeue des 124 documents (`needs_ocr` 82, `ocr_review` 42).

**Mission 04 — Nettoyage de BoursaMind AI**
1. Préparer le dépôt privé `boursamind-ai` : historique propre, `.gitignore` des données, sans secret. La publication a lieu en mission 07.
2. Corriger les bugs 8 à 12 et A3 à A6 de la mission 01 : passerelle `/api/v1` branchée sur M03, authentification et limite de débit sur `/ai/*`, ROOT de `control_api`, tessdata, session localhost.
3. Retirer les pipelines orphelins, en gardant `storage/lake` et `client_api.sqlite`.
4. Traiter les points ouverts de M03 qui relèvent du code.
5. Assurer la portabilité Linux (scripts équivalents aux `.ps1`, `.env.example` complet, Dockerfile préparatoire).
6. Concevoir le mode de génération sans 9B.
7. Prévoir dans la synchronisation le nettoyage des octets `\x00` (leçon de la minuterie `bvmt-index`).

**Mission 05 — Nettoyage de BoursaMind Platform**
1. **Arbitrage avec vous** des 10 pages d'administration et des 8 fichiers hors Git du VPS (NVIDIA, correctifs).
2. Restaurer les tests et la CI depuis `main`, en les adaptant aux suppressions voulues. Commiter le client AI et ses tests.
3. Retirer :
   - la collecte interne ;
   - l'IA embarquée (moteur `/v1`, OpenAI, pgvector, Ollama direct) ;
   - l'ancien client RAG ;
   - le parsing et l'OCR internes.
4. Remplacer les 7 scripts d'intégration du VPS par la consommation de l'AI et de Collector :
   - profils émetteurs ;
   - banques ;
   - BIAT ;
   - indices BVMT ;
   - découverte des PDF.

   Décider du sort de `issuer-sources.json`.
5. Autoriser les URL internes (allowlist), ajouter `BOURSAMIND_AI_*` aux compose et à `.env.example`, ignorer `to_send.rar`, s'appuyer sur les 49 maquettes.
6. Corriger les bugs 13 à 17 de la mission 01. Vérifier la chaîne Alembic `0081` → `0087` sur une copie de `bvmt_copilot`.

## 13. Tableau officiel des 18 missions

| # | Mission | État |
|---|---|---|
| 01 | Audit des trois projets locaux | **PASS (validée)** |
| 02 | Comparaison Local / GitHub / VPS | **PASS (ce rapport), en attente de validation** |
| 03 | Nettoyage de Collector Pro | À faire |
| 04 | Nettoyage de BoursaMind AI | À faire |
| 05 | Nettoyage de BoursaMind Platform | À faire |
| 06 | Tests et audit des trois projets | À faire |
| 07 | Publication des nouvelles versions sur GitHub (dont `boursamind-ai` privé) | À faire |
| 08 | Sauvegarde complète des données du VPS | À faire |
| 09 | Préparation de la nouvelle infrastructure Docker | À faire |
| 10 | Déploiement du nouveau Collector Pro | À faire |
| 11 | Déploiement du nouveau BoursaMind AI | À faire |
| 12 | Déploiement du nouveau BoursaMind Platform | À faire |
| 13 | Connexion des trois services | À faire |
| 14 | Migration et validation des données | À faire |
| 15 | Suppression des anciennes versions (dont l'archivage de BoursaMind-RAG) | À faire |
| 16 | Sécurisation du VPS | À faire |
| 17 | Tests d'intégration et de performance | À faire |
| 18 | Audit final de production | À faire |

## 14. Verdict

**PASS.** Les trois environnements sont identifiés et comparés avec des preuves réelles :

| Projet | Preuves |
|---|---|
| Collector | Conteneurs, images, montages et code exécuté, classés fichier par fichier contre Git ; bases et volumes mesurés |
| Platform | Release `2014fcf`, 15 écarts manuels identifiés par empreinte ; base à `0081` sans dérive |
| Ancien RAG | Version, base et exposition |
| Infrastructure | Services, minuteries (dont la cause de l'échec de `bvmt-index`), cron, nginx, certificats, pare-feu, ressources |

Limites restantes, sans effet sur le verdict :
- le contenu des sauvegardes `/opt/collector-pro/backups` et du bucket S3 n'a pas été ouvert ;
- l'usage éventuel de MySQL par BoursaMind n'a révélé aucun lien ;
- le débit d'inférence sur le CPU du VPS n'est pas mesuré, car cela exigerait d'installer Ollama : ce sera fait en mission 11.

---

## Annexe — Références

**Release Platform active :**
- commit `2014fcfbcbadaf2cd7435796e7ea17c1771d3375`, tree `df57632a` ;
- images GHCR (non utilisées) : backend `sha256:5b7bb57b…`, frontend `sha256:fa6e2b33…`, rag `sha256:c4c1e926…`.

**Images Collector :**

| Image | Digest |
|---|---|
| api | `789acaea22bb` |
| worker | `a3b08f6be9e1` |
| extractor `xlsx-43d0791` | `45afeb7720c8` |
| postgres | `40865bc877a2` |

**Blobs Git des fichiers Platform hors Git :**

| Fichier | Blob |
|---|---|
| `admin_console.py` | `302eafee` |
| `config.py` | `08079040` |
| `ai_settings.py` | `5552c1f2` |
| `chat_service.py` | `a70fa2b7` |
| `fundamentals_service.py` | `dd236057` |
| `scoring_service.py` | `c2807b0a` |
| `site_settings_service.py` | `fd34ed82` |

**Variables d'environnement (noms uniquement) :**
- Conteneurs Collector : `API_KEY`, `READER_API_KEY`, `DATABASE_URL`, `POSTGRES_PASSWORD`, `STORAGE_DIR`, `COOKIE_SECURE`, `CRAWL_DELAY`, `CRAWL_CONCURRENCY`, `FORWARDED_ALLOW_IPS` ; selon le conteneur, `OCR_ENABLED` (extractor), `BVMT_SCHEDULE_SOURCE_ID` (worker), `NVIDIA_API_KEY` (api).
- `backend.env` : 62 noms, dont `AUTO_COLLECT_*`, `BVMT_LIVE_COLLECTION_AUTHORIZED`, `CMF_LIVE_COLLECTION_AUTHORIZED`, `RAG_MODE`, `OPENAI_*`, `REPORT_ARTIFACT_S3_*`, `SECRETS_MASTER_KEY`, `WEATHER_*`. Absentes : `COLLECTOR_PRO_URL`, `BOURSAMIND_AI_*`.
- `rag.env` : 42 noms `BOURSAMIND_RAG_*`.

**Commandes sudo exécutées (toutes en lecture) :**
- `docker ps`, `images`, `volume ls`, `network ls`, `system df`, `inspect` (sans `Env`, sauf extraction des noms) ;
- `docker cp <conteneur>:/opt/collector/app -` (copie sortante) ;
- `docker exec collector-pro-db-1 psql` (agrégats) ;
- `-u postgres psql` (agrégats, `alembic_version`, liste des tables) ;
- `du`, `find`, `ls`, `tar -c` de `/opt/collector-pro` (sans `.env`) ;
- `grep` des vhosts nginx ;
- `journalctl` (8 unités) ;
- `ufw status numbered` ;
- `crontab -l` ;
- lecture des scripts cron aaPanel et de `issuer-preview-*/run` (secrets filtrés).
