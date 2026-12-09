# MISSION M03 — Import optimization & BoursaMind AI completion (M03-FINAL)

Date : 2026-12-09 · Branche : `main` (seule branche) · Aucun push, aucun déploiement, VPS et
Collector Pro non modifiés. Les chiffres ci-dessous proviennent d'exécutions réelles ; les états
« en cours » sont signalés comme tels.

## 1. Synthèse

| Domaine | Résultat |
|---|---|
| Blocage d'extraction | Extraction isolée dans un processus tuable (timeouts par phase, arbre de processus tué), échecs bornés (3) puis isolement persistant, reprise automatique, maintien en éveil. `bo18112026.pdf` : **publié**. Depuis le redémarrage : 0 erreur, 0 quarantaine. |
| Synchronisation | Worker unique (`.venv`, pipeline `m03-2`), tunnel SSH supervisé, limite 64 Mo active, reconcile en cours (voir §4). |
| API | Routeur `/ai/collector` (10 routes Swagger) dans l'application FastAPI existante. |
| Intelligence financière | 12 banques sur 13 couvertes depuis les états publiés ; 1 031 observations dont 808 VERIFIED par identités comptables. |
| RAG | Attribution par identité de document (problème Attijari corrigé), filtres période, reclassement, déduplication, contrôle numérique des réponses, abstention. |
| Tests | 191 réussis, 3 ignorés (opt-in), 0 échec ; 16 tests fonctionnels API exécutés (§9). |

## 2. Documents (catalogue `.sync4-final-20261208`, lecture seule, état au 2026-12-09 11:47)

| Catégorie | Nombre |
|---|---|
| Inventaire Collector (disponibles) | 2 440 (1 448 HTML, 946 PDF, 46 XLSX) |
| Publiés | 1 823 |
| En attente admissibles (`withdrawn` sous l'ancienne configuration, retraités par le reconcile) | 691 à 11:25 (598 HTML, 87 PDF, 6 XLSX) → 613 `withdrawn` restants à 11:47, décroissant (voir §4) |
| Isolés (quarantaine `insufficient_text`, pages non financières) | 4 |
| Exclusions définitives (Collector : extraction `empty` 8 HTML, `unsupported` 5 XLSX, `failed` 2 PDF) | 15 |
| Échecs comptés (`collector_failures`) | 0 |
| Documents > 20 Mo publiés (limite 64 Mo) | 6 |

XLSX : 46 dans l'inventaire = 35 publiés + 6 en attente du reconcile + 5 non supportés par Collector
(exclusion définitive, aucun texte fourni).

## 3. Chunks et embeddings

- Collection unique `collector-corpus`, `qwen3-embedding:0.6b` (dim 1024) sur GPU.
- 68 482 chunks à l'arrêt du 2026-12-08 → 77 273 au 2026-12-09 11:28 (nouveaux documents seulement).
- Aucun ré-embedding inutile : depuis le redémarrage, 803 documents inchangés ont été validés sans
  téléchargement ni embedding (`metadata` + `chroma_lookup`), 173 téléchargés et indexés.
- CPU vs GPU : cosinus ≥ 0,99927 ; GPU ≈ 36× plus rapide (M01).

## 4. État réel de la synchronisation

- Checkpoint Collector : curseur 42 973 (préservé à travers les redémarrages).
- Reconcile : 1 210 / 2 440 au 2026-12-09 11:47 (signature changée par le pipeline `m03-2`,
  reprise depuis 0 en sautant les publiés inchangés). Les documents restants sont surtout des HTML
  génériques en attente, en dernier par la priorité (banques et rapports financiers d'abord).
- Événements Collector postérieurs au checkpoint : traités par `sync_once` après la fin du
  reconcile (même boucle `watch`).
- Tunnel : `scripts/collector-tunnel.ps1` (sonde `/health` toutes les 30 s, reconnexion après
  2 échecs) ; dernier redémarrage 10:42, sonde OK.

## 5. Extraction : aucun document ne peut bloquer le pipeline

- `app/ingestion/extract_job.py` : extraction dans un processus enfant (`CREATE_NEW_PROCESS_GROUP`),
  délai global `BOURSAMIND_EXTRACT_TIMEOUT` (900 s), `taskkill /T /F` au-delà → quarantaine
  `extraction_timeout` ; plantage → `extraction_crashed`.
- Téléchargement borné (`BOURSAMIND_DOWNLOAD_TIMEOUT`, 600 s), OCR par page 45 s puis repli 150 dpi
  120 s.
- Échecs hors panne de service comptés ; au 3e (`BOURSAMIND_MAX_ATTEMPTS`) : isolement persistant
  `processing_failed`. Panne réseau / Ollama / 5xx : non imputée au document, reprise automatique.
- Cause du blocage de 3 h observé : mise en veille du PC (Kernel-Power 42/107). Corrigé par
  `SetThreadExecutionState` et par la reconnexion supervisée du tunnel.
- `bo18112026.pdf` (3,5 Mo) : publié.

## 6. Intelligence financière (Collector → Financial Engine)

`app/rag_backend/bank_statements.py` + `app/ingestion/collector_financials.py` → base dérivée
`<root>/collector_financials.sqlite` (reconstruite atomiquement ; `financial.db` n'est jamais écrit).

- Présentation BCT / NCT 21 : codes AC/PA/CP/PR/CH, notes « (1-3) », « 4.1 », « III-1 », « (3) »,
  négatifs entre parenthèses, colonnes « Variation / Ecart / % », charges imprimées sans signe,
  colonnes « publié / retraité », dates « 31/12/2025 », « 31 décembre 2025 », « déc.-25 ».
- Unités normalisées en TND (mille / millier / K.TND / 1.000 DT ; dinars pour Wifak). Périmètre
  individuel / consolidé déclaré par le document (efd/efc, individuels/consolidés).
- VERIFIED seulement si une identité tient exactement dans la colonne : lignes d'actif = total
  actif, lignes de passif = total passif, lignes de capitaux propres, actif = passif + capitaux
  propres (+ minoritaires), PNB = produits − charges d'exploitation bancaire, PNB → résultat
  d'exploitation → résultat net, résultat net − minoritaires = part du groupe. Lectures ambiguës
  départagées par ces identités, jamais devinées.
- Ratios uniquement sur des chiffres VERIFIED : ROA, ROE (part du groupe en consolidé),
  coefficient d'exploitation, crédits/dépôts, coût du risque, croissance PNB et résultat net.
- Divergences entre sources (ex. chiffres retraités) signalées dans `conflicts`, jamais masquées.

### Observations financières avant / après

| | Avant | Après |
|---|---|---|
| Historique `financial.db` (SIAME, SFBT) | 913 (114 VERIFIED) | 913 (114 VERIFIED), fichiers historiques identiques (14/14 empreintes du manifeste) |
| Banques depuis Collector | 0 | 1 031 observations, 808 VERIFIED, 62 documents |

### Couverture bancaire au 31/12/2025 (métriques distinctes, observations VERIFIED)

| Banque | Individuel | Consolidé |
|---|---|---|
| BIAT | 13 métriques / 14 V | 13 / 11 V |
| BNA | 14 / 27 V | 15 / 30 V |
| STB | 8 / 0 V (état individuel 2025 absent du corpus ; rapport annuel seul) | 16 / 30 V |
| Amen Bank | 14 / 28 V | 6 / 10 V |
| Attijari | 14 / 14 V | — (état consolidé non lu) |
| Banque de Tunisie | 14 / 22 V | 8 / 4 V |
| BH Bank | 5 / 5 V (bilan) | 6 / 5 V |
| UIB | 13 / 13 V | 6 / 4 V |
| UBCI | 5 / 0 V | 10 / 0 V |
| ATB | 5 / 5 V (bilan) | 6 / 3 V |
| BTE | 13 / 9 V | 13 / 7 V |
| Wifak | 12 / 36 V | 12 / 36 V |
| BTL | aucune donnée : états publiés en arabe, chiffres inversés à l'extraction (« 2022 » pour 2024) — exclu plutôt que faux | — |

## 7. Comparaisons bancaires exécutées (API, 31/12/2025, individuel, TND)

| | Amen Bank | BNA | Banque de Tunisie |
|---|---|---|---|
| Total bilan | 12 569,0 MD | 25 039,5 MD | 8 884,4 MD |
| PNB | 590,1 MD | 1 087,1 MD | 531,7 MD |
| Résultat net | 248,7 MD | 274,5 MD | 190,3 MD |
| ROA | 2,04 % | 1,16 % | 2,17 % |
| ROE | 15,16 % | 12,11 % | 13,04 % |
| Coefficient d'exploitation | 41,13 % | 37,32 % | 33,15 % |
| Crédits / dépôts | 86,44 % | 104,47 % | 94,65 % |
| Coût du risque | 1,05 % | 1,40 % | 0,83 % |
| Croissance PNB | 4,16 % | 11,38 % | 4,26 % |

Toutes les valeurs sont VERIFIED, mêmes date, périmètre et devise. Comparaison des 13 banques : 12
retenues, BTL exclue (`no_data`) ; métriques communes aux 12 : total actif, total passif, dépôts.

## 8. RAG : précision

- Attribution par identité du document (`app/rag_backend/issuers.py`) : une banque citée comme
  contrepartie ou dépositaire dans le document d'un autre émetteur n'est plus une preuve. Filiales
  (assurance, SICAV, leasing…) exclues de l'émetteur parent.
- Filtre période : années de la question ; un document de l'année N+1 reste admis (colonne
  comparative N).
- Reclassement : en-têtes génériques pénalisés, passages chiffrés favorisés pour les questions
  financières, prose favorisée pour l'analyse de rapport ; déduplication par empreinte et par texte.
- Réponse Qwen : tout nombre de la réponse doit figurer dans les extraits cités, sinon seuls les
  extraits sont rendus ; abstention sans extrait admissible ; extraits traités comme données.

| Question réelle | Résultat |
|---|---|
| PNB d'Attijari bank en 2025 | « 709 632 milliers de dinars », cité : état de résultat Attijari p.4 (avant : citations de contreparties) |
| Total du bilan d'Amen Bank au 31/12/2025 | « 12 569 041 mille dinars », rapport annuel Amen p.28 |
| Évolution du PNB de la BNA 2024-2025 | 976 → 1 087 MD, +11,4 %, rapport annuel BNA p.40/66/67 |
| Résultat net de la STB en 2025 | 58,7 MD (part du groupe), rapport annuel STB p.77 ; confirmé par l'état consolidé (58 743 kDT, VERIFIED) |
| PNB de la BIAT en 2031 | abstention (`insufficient_context`) |
| Chiffre d'affaires SIAME 2024 | abstention selon la formulation ; chiffre servi par `/ai/financial/compare` (43 019 087 TND, VERIFIED) |

## 9. Tests fonctionnels (exécutions réelles, API locale 127.0.0.1:8765, GPU)

| # | Test | Résultat |
|---|---|---|
| 1 | Analyse rapport BIAT 2025 | 200, 22,6 s : bilan 26 607,0 MD, PNB 1 594,8 MD, RN 385,3 MD (VERIFIED) ; ROA 1,46 %, ROE 16,77 % vs médiane 13,04 % ; extraits par thème ; narration : abstention. |
| 2 | Analyse rapport STB 2025 (consolidé) | 200, 5,2 s : bilan 15 876,5 MD, PNB 743,4 MD, RN groupe 58,7 MD ; ROE 3,77 %, coefficient 52,09 % ; narration : abstention. |
| 3 | Analyse rapport Amen Bank 2025 | 200, 9,7 s : 14 métriques VERIFIED, 7 ratios, position vs pairs ; narration produite et citée (voir limites). |
| 4 | Comparaison 3 banques | 200 : tableau §7, 14 métriques et 7 ratios comparables. |
| 5 | SIAME / SFBT | 200 (`/ai/financial/compare`, 2024) : revenus 43 019 087 vs 836 585 626 TND, VERIFIED, sources et cellules citées. |
| 6 | Donnée inexistante | BIAT 2031 : abstention ; BTL 2025 : `no_data`. |
| 7 | Multi-années | BNA : réponse citée 2024→2025 ; profil API PNB 976,0 → 1 087,1 MD (+11,38 %), RN 254,6 → 274,5 MD (+7,85 %). |
| 8 | API sur le corpus Collector | `search`, `documents`, `answer`, `stats`, `status`, `coverage` : 200. |
| 9 | Sync incrémentale | Reconcile saute les inchangés (803) et ne traite que le nouveau (173) ; événements après le curseur 42 973 traités par `sync_once` en fin de reconcile (§4). |
| 10 | Reprise après interruption | Redémarrage du worker 10:52 : curseur et état du reconcile repris, 0 document perdu ; tests `test_collector_m03` (pipeline retry, tentatives bornées, panne réseau non imputée). |
| 11 | Idempotence | 803 documents revalidés sans téléchargement ni embedding ; aucun chunk dupliqué (ids `{content}:{idx}-{sha}`). |
| 12 | Recherche pendant l'import | 8 recherches concurrentes (4 fils) pendant l'import : 8/8 en 200, 5 résultats chacune, 1,3 – 4,4 s. |

## 10. Performance

- OCR 16 pages : 83,9 s → 16,5 s (8 workers) → 0,9 s (cache).
- Recherche corpus unique : 0 erreur (ancien schéma par document : 10/10 en erreur), ~0,25 s hors
  attente du verrou ; 1,3 – 6 s pendant l'import (attente du verrou du worker).
- Réponse Qwen citée : 2,7 – 4,7 s. Analyse de rapport : 5 – 23 s.
- `stats` : jusqu'à 47 s quand le worker embarque un gros document (verrou exclusif).
- Construction des indicateurs bancaires : ≈ 3,5 min pour 62 documents (pendant l'import).

## 11. Intégrité des données

- 14/14 fichiers historiques identiques au manifeste du 2026-12-07 (dont `financial.db`, vecteurs
  historiques, documents SIAME / SFBT / OTH).
- Checkpoint et vecteurs du worker préservés ; aucun second worker ; aucune écriture hors des
  bases dérivées (`collector_financials.sqlite`).
- Sauvegardes externes : `D:\BoursaMind-backups\M03-20261209\` (plus M01, M02).

## 12. Bugs corrigés (M03-FINAL)

1. Blocage de 3 h : erreur réseau post-veille transformée en quarantaine → `httpx.HTTPError`
   relancé, maintien en éveil, tunnel supervisé.
2. Extraction sans délai effectif → processus isolé tuable, délais par phase.
3. Échecs répétés sans borne → 3 tentatives puis isolement persistant.
4. Attijari / contreparties : attribution par le texte → par identité du document.
5. `rag_integration --local` : `KeyError FINANCIAL_DB_PATH` → configuration centrale.
6. Lecteurs bloqués (`database is locked`) → catalogue en lecture seule.
7. Prompt Qwen au-delà du contexte (HTTP 400) → budget d'extraits centré sur la question.
8. Lecture Chroma transitoire « Error loading hnsw index » pendant une écriture → nouvelle tentative
   sur vue fraîche.
9. Résultat consolidé : total incluant les minoritaires pris pour le résultat du groupe → métrique
   `net_income_group` vérifiée.

## 13. Fichiers

- Ajoutés : `app/rag_backend/{bank_statements,collector_api,collector_rag,issuers}.py`,
  `app/ingestion/{collector_financials,extract_job}.py`, `scripts/collector-tunnel.ps1`,
  `tests/{test_bank_statements,test_collector_rag,test_collector_m03}.py`,
  `docs/pending/M03F-collector-sync-reader.patch`.
- Modifiés : `app/ingestion/{collector_sync,document_pipeline}.py`,
  `app/rag_backend/{financial_ocr,main}.py`, `app/vector_store.py`, `app/config.py`,
  `app/rag/rag_integration.py`, `config/collector_sync.json`, `scripts/start-collector-watch.ps1`,
  `README.md`, `.env.example`, tests existants.
- Supprimés : `docs/pending/M02-deferred-collector-sync.patch` (appliqué) ; worktree temporaire M03 et
  branche `m03` (fusionnée, jonction `storage` retirée sans toucher les données).
- Patch différé : `M03F-collector-sync-reader.patch` retire de `collector_sync.py` l'ancien `answer`
  (remplacé par `collector_rag`). Il est validé sur une copie isolée (26 tests) et sera appliqué à
  un arrêt propre du worker, car le processus d'extraction du worker réimporte ce fichier.

## 14. État git

`main` uniquement, commits locaux (dernier : `52ee049`). `.gitignore` couvre `.venv`, `.env*`,
`storage/`, `.sync4-*`, bases SQLite, modèles et journaux. Aucun secret, modèle ou base active
versionné. Aucun push.

## 15. Verdicts

- **M03 : PASS.** Blocage d'extraction traité et prouvé, API intégrée, intelligence bancaire
  vérifiée, précision RAG démontrée sur des questions réelles, 12 tests fonctionnels exécutés.
- **SYNC.4 : PARTIAL** tant que le reconcile n'est pas terminé et que les événements postérieurs
  au curseur 42 973 ne sont pas traités. Aucun défaut ouvert ; c'est une question de durée.

## 16. Limites restantes

- BTL : états uniquement en arabe, chiffres illisibles à l'extraction → pas d'indicateurs.
- STB individuel 2025 et UBCI 2025 : pas d'identité vérifiable (document absent ou lignes
  illisibles) → chiffres EXTRACTED seulement, exclus des ratios.
- Narration d'analyse : Qwen s'abstient souvent (BIAT, STB). Sur Amen, il a repris l'actif net
  d'une SICAV gérée par la banque, malgré la consigne. La partie chiffrée de l'analyse est
  déterministe et vérifiée ; la narration est indicative.
- Latence lecteur liée au verrou exclusif du worker pendant les gros embeddings (jusqu'à ~47 s).
- Les routes `/ai/collector` suivent le niveau d'accès des autres routes `/ai/*` (usage local). Leur
  exposition à BoursaMind Platform via la passerelle `/api/v1` (scopes clients) reste à décider avec
  le plan de migration.
- Patch `M03F-collector-sync-reader` à appliquer au prochain arrêt propre du worker.
