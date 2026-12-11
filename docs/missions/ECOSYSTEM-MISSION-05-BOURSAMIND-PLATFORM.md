# ECOSYSTEM — MISSION 05 : BoursaMind Platform, nettoyage final, refonte et intégration des API

> **Mise à jour du 10 décembre 2026** · Passe finale **PARTIAL** sur `eco-m05`. Les 60 maquettes ont été examinées. Le frontend Platform, le rapport final et les preuves Chrome sont enregistrés dans le dépôt officiel au commit `310f9ae`. Les résultats et limites ci-dessous décrivent la passe précédente.
> [Rapport final dans le dépôt Platform](<C:/Users/LENOVO/Desktop/workspace/BoursaMind/docs/missions/ECOSYSTEM-MISSION-05-BOURSAMIND-PLATFORM.md>) · [Preuves de validation](<C:/Users/LENOVO/Desktop/workspace/BoursaMind/docs/missions/evidence/m05-frontend/README.md>)

Date : 2026-12-10.

Base de départ : `workspace\BoursaMind`, commit `e427e75` (= `main` local), plus les modifications locales non commitées relevées par les audits. Tout le travail est sur la branche locale **`eco-m05`** (47 commits, plus 3 fusions ; voir le §17). `main` n'a pas bougé. La fusion de `eco-m05` dans `main` attend votre validation, comme pour la mission 04.

## Conditions respectées

- **Rien n'est sorti de la machine** : aucun push GitHub, aucun déploiement, aucune modification du VPS, de sa base ni de ses scripts. Aucun service distant n'a été arrêté.
- **Accès SSH au VPS** : uniquement des lectures (`sudo -n cat` des 15 fichiers modifiés à la main, §9).
- **Aucun secret affiché** :
  - `COLLECTOR_READER_API_KEY` n'a jamais été lue ;
  - le jeton de test Platform → AI et les mots de passe des comptes de test restent dans `D:\BoursaMind-work\m05\secrets` ;
  - le jeton est absent du bundle frontend et des fichiers suivis par Git (vérifié par comparaison, sans l'afficher).
- **Aucune base réelle modifiée** :
  - les migrations ont été testées sur une base isolée (`m05_migtest`) ;
  - les tests PostgreSQL ont tourné sur une base jetable (`m05_pgtests`), supprimée ensuite ;
  - `financial.db` n'a pas été ouvert.
- **Aucun service d'IA payant.** BoursaMind AI tourne en local, avec Ollama.
- **Aucun `docker prune`**, aucun changement de droits récursif.
- **Corpus collecté manuellement** : ni audité ni réindexé.

## 0. Clôture de la mission 04

| Point | État |
|---|---|
| Bascule §14 du rapport 04 | Faite au début de la mission |
| Sauvegarde avant bascule | `D:\BoursaMind-backups\ECO-M05-pre-cutover` : 1 403 sommes SHA-256 revérifiées |
| Migrations de l'AI | Compatibles ; sauvegardes conservées |
| Fusion de `eco-m04` dans `main` (dépôt `boursamindAI`) | Faite en avance rapide ; tests verts après fusion ; branche supprimée |
| Copies de travail temporaires | Supprimées : `D:\BoursaMind-work\m04` (banc 1,3 Go, corpus, builds), `m05\cutover-test`, worktree M04 |
| Conservés | Toutes les sauvegardes de `D:\BoursaMind-backups`, image Docker `boursamind-ai:m04` |
| Worker de synchronisation de l'AI | **Pas redémarré, c'est à vous de le faire.** Le curseur est intact à **44 827** (dernier succès le 2026-12-09 à 20:51:46, aucune erreur), lu sur `/api/v1/status`. |

Au redémarrage, la synchronisation doit reprendre après 44 827.

## 1. Architecture avant / après

| Aspect | Avant (`e427e75` + modifications locales) | Après (`eco-m05`) |
|---|---|---|
| Intelligence financière | Moteur « Financial RAG Engine » interne (`/v1`, Decision Room, tenancy), agents OpenAI, sentiment Ollama/OpenAI, recherche autonome, anti-rumeur, routeur hybride, client BoursaMind-RAG, NVIDIA sur le VPS | **BoursaMind AI uniquement**, via `boursamind_ai_client.py` (contrat `docs/openapi.json` de M04) et `AIGateway`. Routes navigateur `/api/v1/ai/*`. |
| Documents | OCR (tesseract, poppler), formats bureautiques, pipeline documentaire, parsers d'états financiers et de dividendes, revue des chiffres | Plus rien. Platform ne lit que les **valeurs d'indices** du bulletin PDF fourni par Collector Pro. |
| Collecte | Celery `crawl`, tâches d'indexation, minuterie `source-scheduler` sur le VPS | **Collector Pro seul.** Unités systemd : `backend`, `celery-scheduler`, `celery-beat`. |
| Chat | Deux voies (orchestration interne et IA) | Une seule : conversations dans Platform, réponses de BoursaMind AI, quota mensuel par requêtes |
| Frontend | Ancien design `v2-*`, site public `pub-*`/`bm-*`, 2 coques, pages Sentiment, Research, Anti-rumeur, Knowledge | **Une charte, une coque applicative, une coque admin.** `index.css` passe de 4 246 à 301 lignes. |
| Administration | Console locale partielle ; 10 anciennes pages supprimées sans arbitrage | Administration unique : comptes, sécurité, support, supervision, intégrations (§8) |
| Tests | 0 fichier de test backend, CI supprimée | 100 fichiers de test backend, CI restaurée, Vitest et Playwright côté frontend |

Volumes :

| | Avant | Après |
|---|---|---|
| `backend/app` | 335 fichiers, 76 544 lignes | 261 fichiers, 53 221 lignes |
| `backend/tests` | 0 | 100 fichiers |
| `frontend/src` | 229 fichiers, 54 146 lignes | 197 fichiers, 45 927 lignes |
| Dépendances directes (`requirements.txt`) | 28 | 19 |

Ensemble du dépôt depuis `e427e75` : 542 fichiers touchés, +37 814 lignes, −55 728 lignes.

```
Navigateur ──HTTPS──► nginx ──► Platform API (FastAPI) ──► PostgreSQL, Redis
                                  │          └─ Celery scheduler + beat (alertes, surveillance, expirations, sync Collector)
                                  ├─HTTPS / réseau privé déclaré─► BoursaMind AI (jeton serveur, jamais côté navigateur)
                                  └─HTTPS─► Collector Pro (clé chiffrée en base, lecture seule)
```

## 2. Nouveau design : état des 45 maquettes

Le brief parlait de 49 maquettes. L'archive `to_send.rar` (143 Mo, ignorée par Git) contient **45 PDF**, tous analysés. La refonte déjà commencée en local a été reprise et poursuivie, pas recommencée.

**Bilan : 31 conformes, 12 partielles, 2 en écart.**

| Groupe | Maquettes | Conformes | Partielles | Écarts |
|---|---|---|---|---|
| Tableau de bord | 1 | 0 | 1 (contexte international sans données) | 0 |
| Marché, Surveillance, Watchlist | 5 | 5 | 0 | 0 |
| Analyses | 9 | 7 | 2 (vue d'ensemble sans score quand le backend n'en a pas ; historique sans capitaux ni transactions) | 0 |
| Scénarios | 2 | 1 | 1 (fondamentaux N/D renvoyés par `/scenarios/run`) | 0 |
| Portefeuille, Trading virtuel | 9 | 7 | 2 (historique des liquidités en saisie manuelle) | 0 |
| Actualités, Veille juridique | 5 | 2 | 1 (détail juridique en modale) | 2 (Médias sociaux : aucune API) |
| Mes notes, BoursaMind AI | 5 | 2 | 3 (éditeur markdown ; pas de corbeille de conversations ni de pièce jointe) | 0 |
| Support, Paramètres | 9 | 7 | 2 (double authentification et déconnexion automatique indisponibles ; libellé « Fermer ») | 0 |

- **Détail page par page** : `evidence/m05/conformity.md`, et `conformity-A.md` à `conformity-F.md` par groupe.
- **Écarts sur toutes les pages** :
  - monogrammes à la place des logos de sociétés, faute de source de logos ;
  - icônes au trait à la place des icônes pleines.
- **Pages sans maquette**, construites selon la charte : indices, OPCVM, calendrier, fondamentaux, analyse technique, décision, stratégies, guide, glossaire, score, journal, rapports, publications, abonnement, profil, espace professionnel, 14 écrans d'administration, site public, authentification, statuts, 404.
- **Responsive** : chaque page est capturée en bureau (1440) et en mobile (390). Les 14 tests Playwright tournent dans les deux formats.

### Captures

- **Sélection** : `evidence/m05/shots/` (20 images).
- **Jeu complet** : `D:\BoursaMind-work\m05\shots\final\` (180 images).
- **Images de la sélection** :

  | Domaine | Captures |
  |---|---|
  | Tableau de bord | `dashboard-desktop`, `dashboard-mobile` |
  | Marché | `A-market-desktop`, `A-notifications-desktop` |
  | Analyses et scénarios | `B-chart-desktop`, `B-chart-mobile`, `B-compare-desktop`, `B-scenarios-desktop` |
  | Portefeuille et trading virtuel | `C-portefeuille-vue-ensemble-desktop`, `C-trading-virtuel-desktop` |
  | IA, notes, support, paramètres | `D-ai-conversation-desktop`, `D-notes-chatbot-desktop`, `D-support-desktop`, `D-settings-desktop`, `D-social-desktop` |
  | Administration | `E-supervision-desktop`, `E-client360-desktop`, `E-integrations-desktop` |
  | Site public | `F-accueil-desktop`, `F-accueil-mobile` |

## 3. Graphiques d'analyse conservés (§4)

Le moteur graphique n'a pas été remplacé ; seul son habillage suit la charte (couleurs, typographie Inter et JetBrains Mono pour les axes, boutons, panneaux). Les fonctions ci-dessous ont été contrôlées dans le navigateur.

| Famille | Fonctions |
|---|---|
| Représentation | Chandeliers, barres, aire, Heikin-Ashi ; fréquences jour, semaine, mois, trimestre, année |
| Indicateurs | Indicateurs techniques et moyennes mobiles paramétrables |
| Dessin | Tracés : lignes, flèches, rectangles, figures, réticule, aimant, annuler/rétablir, effacer |
| Analyse | Motifs chartistes, supports et résistances, comparaison, objets, « Mes analyses » |
| Positions | Simuler une position, ajouter une position, « Mes positions » sur le graphique |
| Stratégies | Mes stratégies, création, backtest (moteur `strategy_engine`) |
| Données | Volume, détails, export, historique paginé avec la source officielle |

Une précision de journal est ajoutée : la provenance de chaque barre (source, URL, montant, transactions), portée du VPS (§9). Le composant `CandleChart.tsx`, inutilisé, est conservé parce qu'il fait partie du moteur protégé : dites-moi s'il peut partir.

## 4. Ancien design supprimé

| Élément | Avant | Après |
|---|---|---|
| CSS (`index.css`) | 4 246 lignes | 301 lignes |
| Classes de l'ancien design | `v2-*`, `pub-*`, `bm-*`, `admin-shell`, scénarios | Aucune |
| Police | Manrope (site public) | Inter seule, JetBrains Mono pour les axes |
| Kit UI | Ancien kit (`Badge`, `DataTable`, `Metric`, `PageHeader`, `Panel`, `States`, `Status`, `Tabs`, `Terminal`, `Tooltip`) | Supprimé |
| Thèmes et coques | Plusieurs | Un thème, une coque |

Autres suppressions :

- **Graphiques génériques non utilisés** : `TimeSeriesChart`, `Sparkline`, `BarsChart`, `RadarCompare`, `Donut`, `Breadth`.
- **Coque et composants** : `WorkspaceSidebar`, `use-media-query`, `ActiveContextBar`, `CitationList`, l'ancien kit public, `RagPipeline`.
- **Pages** : Sentiment, Research, ResearchWorkflow, AntiRumor, Knowledge, SymbolPage.
- **Bibliothèques** : `lib/rag.ts`, `sentiment.ts`, `score.ts`, `research*.ts`, `anti-rumor.ts` ; les composants `CompanySentiment`, `CompanyDocuments`, `CompanySwot`, `ScorePanel`, `components/score/*` ; le proxy `/v1`.
- **Vérification** : une recherche des fichiers non référencés et `ts-prune` ne trouvent plus de fichier mort. Il reste quelques fonctions d'appel API exportées et inutilisées.

## 5. Code redondant supprimé (§5, §10)

**Backend** (commits `d8b0d72`, `01e6ca9`, `d6e01de`, `69adf22`, `05ad131`, `6848a41`, `d12902d`) :

| Catégorie | Supprimé |
|---|---|
| IA interne | Moteur RAG interne (chunking, embeddings, recherche, `/v1`, tenancy) ; agents et réglages OpenAI, Ollama, DeepSeek, NVIDIA ; sentiment ; recherche autonome ; anti-rumeur ; routeur hybride ; client BoursaMind-RAG ; orchestration de chat interne ; prompts |
| Documents | OCR et formats xls/xlsx/docx ; intake financier et intake Collector ; parsers d'états financiers et de dividendes ; reconstruction des états ; `extract_bulletin_from_bytes` |
| Tâches Celery | Indexation, sentiment, recherche, crawl |
| Dépendances | `openai`, `tiktoken`, `bs4`, `soupsieve`, `lxml`, `openpyxl`, `et-xmlfile`, `xlrd`, `olefile`, `python-docx`, `distro`, `jiter`, `tqdm`, `regex`, `requests`, `sniffio`, `charset-normalizer`. Image Docker sans tesseract ni poppler. |
| Scripts et configuration | `scripts/ci/live-*`, `local-ci*`, `docker-compose.financial-acceptance.yml`, `scripts/staging/*`, `validate_environment_pair.py` (paires de clés RAG), `app/seed_companies.py` (sociétés de démonstration non vérifiées), variables `OPENAI_*`, `BOURSAMIND_RAG_*`, `SENTIMENT_*`, `ASSISTANT_*`, `ENGINE_*`, `RESEARCH_*`, `AI_DOMAIN` |
| Documentation | 6 documents RAG, document technique produit (source, générateur, 15 images), `collector-integration.md` (ancien collecteur) ; 35 documents de référence réalignés |
| Qualité | `ruff check` propre (244 erreurs héritées corrigées) |

**Conservé :**

- calculs boursiers, indicateurs, scoring, graphiques, stratégies, rapports, paper trading ;
- workflow de recherche institutionnelle, dont le brouillon est désormais déterministe ;
- lecture des indices depuis les bulletins fournis par Collector Pro ;
- **toutes les tables historiques** et toutes les migrations.

## 6. Administration finale (§8)

**Audit des 10 anciennes pages** (`D:\BoursaMind-work\m05\audit\admin.md`) et décisions :

| Ancienne page | Décision |
|---|---|
| Users | Intégrée : comptes du personnel et rôles, réinitialisation du mot de passe avec révocation des sessions. **Désactivation seulement, aucune suppression définitive.** |
| Security | Intégrée (`/admin/security`) : journal d'audit filtrable, comptes admin et sessions actives, échecs de connexion |
| Support admin | Intégrée : file des tickets, réponses, statut, priorité, messages de contact |
| Professional Assignments | Intégrée : affectation client → intermédiaire dans Client360 |
| Observability | Remplacée par **Supervision** (`/admin/monitoring`) : `task-health`, `task-runs`, métriques au clic (dégradation propre si nginx renvoie 404) et santé des services (migration, tâches, BoursaMind AI, données Collector) |
| Operations | Abandonnée : les jobs crawl, collecte et RAG ne sont plus dans Platform ; les relances Collector restent dans Intégrations |
| Data Control Center | Abandonné ; l'état des données est dans Intégrations et dans la Santé |
| Companies, Company Detail | Abandonnées (référentiel maîtrisé par Collector Pro) |
| Analytics | Abandonnée |
| AI Settings | Abandonnée : aucun réglage de moteur dans l'administration. Le **quota assistant par client** est gardé dans Client360. |

**Administration finale :**
- Vue générale.
- Clients, demandes, Client360.
- Offres et abonnements.
- Support.
- Supervision.
- Sécurité.
- Intégrations : Collector Pro seul, plus le statut BoursaMind AI en lecture.
- Site web, paramètres.

**Ajouts M05 :**
- `GET /admin/users/{id}`, `/admin/task-health`, `/admin/task-runs`, `/admin/metrics`.
- `/api/v1/notifications` : liste, non lues, lecture, « tout lire » et suppression. Le champ `deletable` est faux pour une diffusion de la plateforme.
- `GET /api/v1/market/quotes?symbols=` : 100 cotations en une requête, au lieu d'environ 76 appels qui atteignaient la limite de débit.

**Offres** :
- Les modules `anti_rumor` et `collection` sont retirés du catalogue : aucune route ne les exigeait. Les permissions déjà stockées les ignorent.
- Libellés renommés : « Aide à la décision », « Espace de recherche professionnel ».
- Les textes d'offres ne citent plus Decision Room, RAG, anti-rumeur ni collecte.

**Décisions prises par défaut, à valider par vous :**

1. Les canaux Support et Contact restent ouverts, et leur traitement est rétabli dans l'administration.
2. L'offre intermédiaire est maintenue, avec les affectations.
3. Le quota assistant est fixé par client, sur la base de l'offre.
4. Aucune suppression définitive de compte : désactivation seulement. Les obligations légales et la question de l'anonymisation restent à trancher.
5. La revue des documents financiers Collector n'est plus dans Platform. La table `collector_financial_reviews` est conservée comme historique.
6. Le tableau des offres de `PRODUCT_RELEASE_HANDOFF.md` est à valider par le métier.

## 7. Intégration Collector Pro (§7)

- **Rôle de Collector Pro** : il est le seul collecteur externe. Platform le lit en HTTPS, avec une clé chiffrée en base (`SECRETS_MASTER_KEY`). Seule exception : les fixtures loopback explicitement marquées, réservées aux tests.
- **Correctif des octets nuls de la mission 03** : appliqué (`ebbdff4`).
- **Cause de l'échec `bvmt-index`** (§8 de ce rapport) : supprimée.
- **Vérifications par les tests de contrat**, avec des fixtures Collector et sur PostgreSQL :
  - indices et sessions ;
  - bulletins officiels (en-tête BVMT, date de séance, valeurs à 3 décimales, refus des bulletins ambigus) ;
  - curseur de synchronisation et relance ;
  - provenance ;
  - état de synchronisation affiché dans Intégrations.
- **Données de marché en base de dev** : 17 022 cours et indices jusqu'à la séance du 27/11/2026, source « BVMT - historique officiel des cotations ».
- **Pas de test réel Collector Pro → Platform.**
  - Il faudrait une clé de lecture dédiée à la plateforme. Je n'en ai aucune que j'aie le droit de lire, et en émettre une sur le VPS modifierait la production.
  - La table `data_sync_runs` de la base de dev est vide.
  - À faire en mission de déploiement, ou avec une clé que vous fournissez.
- **Scripts actifs du VPS** : non modifiés.
  - Les scripts d'intégration du VPS importent `document_pipeline`, supprimé : ils seront à retirer au déploiement.
  - Les scripts `systemd-backup.sh` et `systemd-restore-rehearsal.sh` sauvegardent encore la base `boursamind_rag`, qui existe toujours en production : c'est un état transitoire, documenté.

## 8. Correctif bvmt-index

- **Cause** : PostgreSQL refusait U+0000 dans `publications.extracted_text`. Le texte extrait des PDF par `apply_extraction` portait des octets nuls, ce qui interrompait l'import horaire (`invalid byte sequence for encoding "UTF8": 0x00`, 305 échecs relevés en M02).
- **Correction** (`ebbdff4`) :
  - le patch de la mission 03 est appliqué ;
  - `extract_pdf_text` retire les caractères de contrôle du texte, des pages et du titre ;
  - le pipeline documentaire fautif est supprimé ensuite (§5) ;
  - Platform ne lit plus que les indices, depuis un texte déjà nettoyé.
- **Test** : `tests/test_document_control_characters.py`.
- **VPS** : le script hors Git `sync.py` n'est pas modifié. Il sera remplacé par la nouvelle release lors du déploiement.

## 9. Modifications manuelles du VPS (§9)

Classement des 15 fichiers, récupérés en lecture seule et comparés à la release `2014fcf`, à `origin/main` et au code local : `evidence/m05/vps-15-classification.md` (méthode détaillée : `D:\BoursaMind-work\m05\audit\vps-mods.md`).

| Classe | Nombre | Fichiers |
|---|---|---|
| Obsolètes : IA NVIDIA, mode de réponse RAG, ancien orchestrateur RAG | 7 | `config.py`, `schemas/ai_settings.py`, `admin_console.py`, `chat_service.py`, `site_settings_service.py`, `rag_response_generation.py` (hors Git), `BoursaMind-RAG/.../orchestrator.py` |
| Correctifs utiles portés en M05 (`e1f33c9`) | 3 | confiance des chiffres officiels dans le score ; provenance des barres (schéma et agrégation) |
| Déjà présents en local, en version plus stricte | 3 | rendement du dividende limité aux exercices récents ; fréquences du graphique ; annualisation `periods_per_year` |
| Sans objet dans la nouvelle architecture | 2 | alias de trésorerie (`financials.py`, extraction déléguée à l'AI) ; lecture positionnelle des cours dans le PDF (`bulletin.py` : Platform ne lit plus que les indices, les cours viennent de Collector Pro) |

Ne sont pas recopiés :
- le drop-in NVIDIA ;
- `backend.env.pre-*` ;
- le `dist` retouché à la main ;
- les droits 777/666.

Ce sont des configurations propres à la production, à nettoyer en mission de déploiement.

## 10. Base de données et migrations (§11)

- **Chaîne testée** : de `0081` (production) à `0087` (tête). Revisions `0082` à `0087`, une seule tête, aucune fusion.
- **Test sur la base isolée `m05_migtest`** (`evidence/m05/migration-0081-head.json`) :
  - schéma 0081 : 123 tables ;
  - 366 lignes semées dans 122 tables (utilisateurs, abonnements, portefeuilles, paper trading, transactions, historiques, configurations, secrets chiffrés) ;
  - montée à 0087 : 129 tables, **0 problème d'intégrité**, toutes les lignes retrouvées ;
  - **retour à 0081 identique**, puis remontée OK.
- **Nouvelles tables** :
  - `analysis_strategies`, `analysis_strategy_runs`, `analysis_strategy_versions` ;
  - `collector_financial_reviews`, `data_integrations`, `data_sync_runs`.
- **Nouvelles colonnes** : `chart_drawings` (anchors, line_style), `documents` et `scraped_pages` (états de traitement), `index_values.source_sha256`, `subscription_status_history` (action, anciennes et nouvelles valeurs), `subscriptions` (`full_access`, `module_permissions`).
- **Aucune table supprimée.** Les tables de l'IA historique (`document_chunks` pgvector, Decision Room, tenancy) restent, non utilisées par le code, pour ne perdre aucune donnée.
- `SECRETS_MASTER_KEY` est inchangée : les secrets chiffrés restent lisibles.
- **Tests PostgreSQL** : 12 réussis sur base jetable (migrations durcies, intégrations de données, Celery avec Redis).

## 11. Intégration BoursaMind AI (§6)

- **Client** (`boursamind_ai_client.py`) :
  - un seul chemin de transport, contrat v1 : status, issuers, answer, search, documents, financials, history, compare, reports ;
  - le `request_id` du corps et de l'en-tête doit concorder ;
  - erreurs typées (code, statut HTTP, nouvel essai, quota consommé, durée) ;
  - réponses compressées refusées.
- **Configuration** :
  - `BOURSAMIND_AI_ENABLED`, `BOURSAMIND_AI_URL`, `BOURSAMIND_AI_TOKEN` (`SecretStr`, côté serveur seulement) ;
  - `BOURSAMIND_AI_HTTP_ALLOW` : HTTP en clair seulement en loopback ou sur le réseau privé déclaré, HTTPS sinon (refus au démarrage en production) ;
  - délais `BOURSAMIND_AI_*` ;
  - attente côté interface : 120 s pour une réponse rédigée.
- **Passerelle `AIGateway`** :
  - correspondance ticker → émetteur ;
  - messages d'erreur en français ;
  - citations sans empreintes ni identifiants internes ;
  - aucun contexte privé (notes, portefeuille) envoyé à l'AI, ce qu'un test vérifie.
- **Tests avec la vraie API locale** :
  - depuis le conteneur Platform : status, financials BIAT, compare, documents, chat avec citation → 200 ;
  - l'état `boursamind_ai` s'affiche dans la santé admin ;
  - un échange réel avec citations a été fait dans le navigateur, dans `/app/ai` et dans le panneau de Mes notes ;
  - test opt-in `test_boursamind_ai_live.py` : réussi.
- **BoursaMind-RAG** : plus aucune dépendance. Runbook, manifeste de release, connecteur admin et variables sont retirés.

## 12. Sécurité (§13)

| Point | Constat et action |
|---|---|
| Authentification et sessions | Jetons courts plus refresh révocables en base. Changement de rôle, réinitialisation et désactivation révoquent les sessions. Login limité à 5 tentatives par minute, échecs visibles dans l'administration. |
| Autorisations | Contrôle des routes sans authentification (sonde du schéma OpenAI) : seules répondent les routes publiques prévues (health, `public/*`, config et CSRF d'auth, logout, référentiel support). Modules d'offre vérifiés côté serveur. Administration séparée, avec sa propre connexion. |
| CSRF et CORS | Liste d'origines explicite ; la vérification avant production refuse `*`. Vérifié dans le navigateur : une origine non déclarée (`127.0.0.1:3000`) reçoit 403 à la connexion. |
| Secrets | Aucun secret dans le code ni dans Git. Clés d'intégration chiffrées (Fernet, `SECRETS_MASTER_KEY`). Jeton AI absent du bundle (vérifié). `/admin/metrics` bloqué par nginx en production. |
| Validation des entrées | Schémas pydantic, lots bornés (100 symboles, 500 notifications), URL Collector et AI validées (SSRF, schéma, port). |
| SQL | Aucune requête SQL interpolée (recherche dans tout `app/`). |
| Débit | 240 requêtes par minute et par IP au niveau global, plus les limites spécifiques. La page Marché ne déclenche plus de 429 grâce aux cotations groupées. |
| Dépendances | `pip-audit` sur `requirements.lock` : aucune vulnérabilité. `npm audit` (complet et `--omit=dev`) : 0. |
| Défauts corrigés | Le runbook de production et `conftest.py` utilisaient `BVMT_SKIP_DOTENV`, que `app.config` ne lit plus. La vérification avant production aurait chargé un `.env` parasite, et la suite de tests lisait le `.env` local. |

## 13. Performances (§13)

Banc `backend/scripts/performance_smoke.py`, sur la pile Docker locale, concurrence 8 (`evidence/m05/performance-smoke.jsonl`) :

| Charge | Requêtes | Erreurs | p50 | p95 | p99 | Débit |
|---|---|---|---|---|---|---|
| Santé | 300 | 0 | 27 ms | 51 ms | 143 ms | 254 req/s |
| Investisseur (tableau de bord, ticker, cotation, historique, séries de graphique, notifications, statut AI) | 180 | 0 | 143 ms | 296 ms | 384 ms | 48 req/s |
| Administration (vue générale, clients, utilisateurs, audit, santé des tâches, paramètres) | 180 | 0 | 67 ms | 119 ms | 481 ms | 92 req/s |

**Frontend :**
- bundle d'entrée de 452 916 octets et polices de 135 024 octets, sous les budgets vérifiés à chaque build ;
- les pages se chargent en 0,6 à 3,1 s, réseau inactif atteint, dans le parcours réel (§14) ;
- cotations limitées à 6 requêtes simultanées, puis une seule requête groupée.

**Réponses rédigées par l'AI** : environ 12 s en local avec GPU. Sans GPU sur le VPS, M04 a mesuré 60 à 85 s : c'est le choix à faire en mission 11.

## 14. Tests (§12)

| Suite | Résultat |
|---|---|
| Backend complet, Windows (SQLite) | **898 réussis**, 21 ignorés (PostgreSQL, Redis, AI réelle), 0 échec. Avant M05 : 297 échecs et 167 erreurs. |
| Backend, PostgreSQL et Redis sur base jetable | 12 réussis, 1 ignoré (worker Celery vivant) |
| Backend, Linux (conteneur Python 3.12 neuf, installation de `requirements-dev.txt`, Ruff) | Ruff propre, **901 réussis**, 18 ignorés, 0 échec |
| `ruff check` | propre |
| Frontend : `tsc -b`, build et budgets | OK |
| Frontend : `npm test` (Vitest) | 6/6 |
| Frontend : `npm run e2e` (Playwright, API simulée, bureau et mobile) | 14/14 |
| Frontend : `npm ci` depuis l'arbre commité, puis build, tests et audit | OK, 0 vulnérabilité |
| Parcours réel dans Chrome (pile Docker, BoursaMind AI locale, base de dev) | **43 pages, 0 erreur console, 0 réponse API ≥ 400** : investisseur 19 pages bureau et 4 mobile, administrateur 10 pages bureau et 2 mobile (`evidence/m05/browser-real-run*.json`) |

**Couverture de la suite backend :**
- authentification, utilisateurs, abonnements, administration, sécurité ;
- marché, tableau de bord, portefeuilles, paper trading, graphiques, stratégies ;
- Collector Pro, BoursaMind AI (client, passerelle, test réel opt-in), migrations ;
- permissions, erreurs HTTP, notifications, cotations groupées.

**Tests restaurés depuis GitHub `main`** : 97 fichiers, adaptés à la nouvelle architecture.

- **Supprimés, car ils testaient des fonctions abandonnées** : RAG, OCR, Decision Room interne, parcours de l'ancien admin. Liste dans `D:\BoursaMind-work\m05\removed-tests.txt`.
- **Ajoutés** : `market_seed.py`, routeur de test qui remplace les anciennes routes d'ingestion, et `fake_ai.py`.

**CI restaurée** (`.github/workflows/ci.yml`) :
- lint, tests backend et intégration (« BoursaMind AI boundary ») ;
- frontend (Vitest, typecheck, build) et Playwright ;
- audits de sécurité, validation Compose et image.

**Correctif de dépendances de test** : l'ancien nettoyage avait retiré `pytest`, `aiosqlite`, `pytest-asyncio` et `psycopg2-binary` de `requirements-dev.txt`. Ils sont rétablis (`60a1b8f`) ; sans eux, la CI ne pouvait pas tourner.

## 15. Pile locale

- **BoursaMind AI** : l'API locale (port 8001) a servi pendant la mission. Je l'arrête à la fin.
- **Worker et beat Docker** : redémarrés sur le nouveau code. Ils n'enregistrent plus les tâches supprimées.
- **Image frontend locale** : reconstruite.
- **Données de test en base de dev** :
  - comptes `m05-investor@example.com`, `m05-admin@example.com` et `m05-test-intermediaire-76702@example.com` ;
  - watchlist, alertes, positions, liquidités, capital virtuel, note, conversations IA ;
  - un message de contact et une réponse au ticket TIC-000001.

## 16. Limites et points ouverts

1. **Collector Pro** : pas de synchronisation réelle Platform ← Collector Pro faute de clé dédiée (§7). Le README le signale aussi.
2. **Maquettes sans API** :
   - médias sociaux, contexte international, logos ;
   - alertes à plusieurs conditions ;
   - corbeille de conversations et pièces jointes AI ;
   - double authentification, durée de session.

   Ces pages affichent un état vide propre, sans fausses données.
3. **Endpoints à compléter** :
   - fondamentaux dans `/scenarios/run` (aujourd'hui N/D, alors que `/ai/companies/{t}/financials` les a) ;
   - GET du quota assistant pour Client360 ;
   - capitaux et transactions par séance dans l'historique du graphique ;
   - motifs de `/investor-score` encore en anglais.
4. **Les 6 décisions métier du §6.**
5. **Production** :
   - la base `boursamind_rag`, le service `boursamind-rag`, la minuterie `source-scheduler`, le worker crawl, le drop-in NVIDIA et les scripts d'intégration qui importent `document_pipeline` sont à retirer au déploiement ;
   - `systemd-restore-rehearsal.sh` attend encore la révision `0075`, à mettre à jour avec la release.
6. **Génération sans GPU sur le VPS** : à décider en mission 11 (cf. M04).
7. **Frontend** : pas de script `lint`, l'étape « si présent » de la CI est sautée. Il reste quelques fonctions d'API exportées et inutilisées dans `lib/*`.
8. **Ordres simulés en local** : refusés faute de séance EOD exploitable dans la base de dev ; la capture de l'onglet Ordres est vide.

## 17. État Git

- Dépôt `workspace\BoursaMind` :
  - branche **`eco-m05`**, tête `60a1b8f` ;
  - 47 commits (dont 26 « M05 FE »), plus 3 fusions ;
  - arbre propre ;
  - `main` toujours à `e427e75`.
- La branche `eco-m05-fe` est fusionnée puis supprimée, et son worktree retiré.
- Aucun push.
- Dépôt `boursamindAI` : `main` à `11d560e` (M04). Ce rapport et ses preuves (`docs/missions/evidence/m05/`) sont ajoutés **non suivis**, à côté des rapports 01 à 04.

Principaux commits backend et transverses :

| Commit | Objet |
|---|---|
| `0149b34` | Client BoursaMind AI (travail local repris) |
| `ebbdff4` | §7 bvmt-index, octets nuls |
| `e1f33c9` | §9 correctifs VPS portés |
| `d8b0d72` | §5-§6 IA interne supprimée, BoursaMind AI branché |
| `f09df0f` | §8 administration (comptes, sécurité, support, affectations, santé) |
| `01e6ca9`, `d6e01de` | §6/§10 une seule voie de chat, un seul transport AI |
| `d92f376` | §8 notifications et monitoring |
| `69adf22` | §5/§10 OCR, formats, dépendances, scripts |
| `a667a6b` | §12 tests et CI restaurés |
| `05ad131` | §5/§12 BoursaMind-RAG retiré du déploiement |
| `20daffa` | §13 banc de performance |
| `a9353e8`, `6fa135e`, `d12902d` | §10 documentation |
| `6848a41`, `73aa103` | §10/§12 Ruff, code mort, `AI_DOMAIN` |
| `df4dde8`, `35c958a` | §8/§13 cotations groupées, notifications, offres |
| `6d42fa4` | Fusion de la refonte frontend |
| `2dc0139`, `60a1b8f` | Corbeille des notifications, README, dépendances de test |

## 18. Verdict

**PASS avec réserves.**

- **Fait :**
  - une architecture et une seule interface ;
  - plus de RAG, d'OCR ni de scraping dans Platform ;
  - BoursaMind AI branché réellement et testé ;
  - Collector Pro seul collecteur ;
  - administration unique ;
  - migrations 0081 → 0087 prouvées sans perte ;
  - suites backend et frontend vertes, parcours réel propre, dépendances sans vulnérabilité.
- **Réserves :**
  - synchronisation Collector Pro non testée en réel (clé requise) ;
  - 12 maquettes partielles et 2 en écart, faute de données ou d'API ;
  - 6 décisions métier de l'administration à valider ;
  - nettoyage de production à faire au déploiement.

La fusion de `eco-m05` dans `main` attend votre validation. Je ne commence pas la mission 06 sans votre accord.
