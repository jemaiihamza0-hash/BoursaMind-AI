# MISSION M03 — Intelligence financière complète & finalisation de la synchronisation (M03-FINAL)

Date : 2026-12-09 · BoursaMind : branche `main`, commit local `9d3413d` · Collector Pro (local) :
branche `codex/m03-extraction-quality`, commit local `a4ff8dc`. Aucun push, aucun déploiement, VPS
non modifié (SSH en lecture seule). Tous les chiffres proviennent d'exécutions réelles du 2026-12-09
sur le corpus `.sync4-final-20261208`.

## 1. Synthèse

| Domaine | Résultat |
|---|---|
| Couverture financière | 329 documents (257 états financiers, 72 rapports annuels), 111 émetteurs (83 du registre), 14 secteurs. 6 434 observations dont 3 308 VERIFIED (84 émetteurs) ; 66 118 lignes imprimées conservées (50 766 distinctes). |
| Arabe | BTL lisible : 86/86 valeurs VERIFIED sur l'échantillon de contrôle. Dans la base : 166 observations arabes, dont 109 VERIFIED (BTL, Al Baraka, QNB, Best Lease, SRTGN), et 6 578 lignes arabes conservées. |
| Qwen / précision | Jeu d'évaluation de 38 questions. Pipeline M03 : **36/38**. Qwen seul sur passages (comportement antérieur) : **13/38**. Chiffres : 28/28 (FR, AR, EN). Ratios, évolution et comparaison : 4/4. Questions pièges : 3/3, aucune valeur inventée. |
| Latence | Recherche : p50 2,93 s (avant, pendant import) → 0,69 s (après, worker au repos). Réponses chiffrées : ~0,01 s (moteur). Mesure après pendant import : non encore possible (aucun import depuis 14:33), voir §6. |
| Synchronisation | Réconciliation terminée (2 440/2 440 à 14:25). Événements postérieurs traités : curseur 42 973 → 44 777. Patch différé appliqué à l'arrêt propre. 0 échec, 0 document bloquant. |
| API | `/ai/collector` : 15 routes Swagger dans l'application FastAPI existante, sans API parallèle. |
| Tests | BoursaMind : 200 réussis, 3 ignorés, 0 échec. Collector Pro : 35 réussis (image Docker locale). |

## 2. Couverture (base dérivée `collector_financials.sqlite`, reconstruite le 2026-12-09 13:35 UTC)

| Secteur | Émetteurs | Documents | Observations | VERIFIED | Lignes |
|---|---|---|---|---|---|
| Banques | 21 | 82 | 1 421 | 1 116 | 27 665 |
| Industrie | 18 | 63 | 1 709 | 777 | 13 638 |
| Distribution | 8 | 33 | 711 | 334 | 4 873 |
| Assurance | 16 | 32 | 240 | 75 | 4 722 |
| Sociétés non classées (non enregistrées) | 17 | 25 | 561 | 226 | 3 726 |
| Leasing | 8 | 22 | 452 | 150 | 4 142 |
| Agroalimentaire | 3 | 13 | 332 | 150 | 1 433 |
| Holdings | 3 | 12 | 304 | 146 | 1 478 |
| Immobilier | 3 | 11 | 136 | 58 | 1 071 |
| Transport | 2 | 8 | 120 | 62 | 735 |
| Technologie | 3 | 8 | 254 | 86 | 1 348 |
| Investissement (SICAF/SICAR) | 3 | 5 | 176 | 112 | 687 |
| Microfinance | 1 | 2 | 18 | 16 | 600 |
| Inconnu (états illisibles) | 10 | 13 | 0 | 0 | 0 |

- Avant M03-FINAL : banques seulement, 62 documents, 1 031 observations, 808 VERIFIED, aucune
  ligne non reconnue conservée.
- Documents sans observation : 52 états sur 257, 28 rapports annuels sur 72.
- Validé hors ligne sur les 251 états PDF (même texte que la base) :
  - VERIFIED : 1 671 → 2 561 ;
  - documents sans aucune ligne : 49 → 27 ;
  - aucune régression document par document entre les passages successifs.
- `financial.db` n'est jamais écrit. Les 913 observations historiques (SIAME, SFBT) sont inchangées.

## 3. Moteur financier multi-secteur (§1, §2)

- **Dictionnaire extensible** `config/financial_concepts.json` :
  - profils `bank`, `insurance`, `leasing`, `company`, avec phrases de détection ;
  - concepts et synonymes en FR, AR et EN ;
  - identités déclaratives (totaux et chaînes) ;
  - vocabulaire des questions.

  Ajouter un synonyme ou un concept ne demande aucun code. Le registre des émetteurs (`config/issuers.json`, environ 90 émetteurs avec secteur, alias, fichiers et domaines) l'est aussi. Un émetteur non enregistré garde le radical du nom de ses états.
- **Profils.**
  - Les assureurs sont reconnus avant les codes BCT. Ils numérotent aussi AC/PA, et 16 d'entre eux étaient auparavant classés « banque ».
  - Tableaux Brut / Amortissements / Net et Brut / Cessions / Net : colonnes nettes retenues si brut − amortissement = net.
- **Normalisation.**
  - Unités : « Exprimé TND », « en TND », « أ.د.ت », « الوحدة: 1 000 دينار » (ordre visuel), « ألف دينار ».
  - Dates `aaaa/mm/jj`.
  - Colonnes « publié / retraité » dont la date est sur les lignes suivantes (BH, BTK).
  - Signes « - 5 154 033 » : les deux lectures sont testées, les identités tranchent.
  - Glyphes arabes de présentation (U+FB50–FEFC), ی/ک/ھ.
  - Lignes arabes stockées en ordre visuel (montants en tête).
- **Rien n'est jeté.** Toute ligne d'état est stockée dans `line_items` (libellé, code, valeur, page, ligne brute), même non reconnue. Elle est interrogeable par `financials/statements` et `financials/search`.
- **Calcul déterministe** (Decimal) :
  - ratios : ROA, ROE (part du groupe en consolidé), coefficient d'exploitation, crédits/dépôts, coût du risque, marges, capitaux propres/actif, liquidité générale, endettement, sinistralité ;
  - croissances ;
  - comparaisons à même date d'arrêté et même périmètre ;
  - distributions sectorielles : médiane, quartiles, classement.

  Les ratios n'utilisent que des valeurs VERIFIED.
- **Détection d'incohérences.**
  - Pour chaque (émetteur, indicateur, période, périmètre), la meilleure valeur est retenue dans cet ordre : VERIFIED, puis états avant rapport annuel, puis document clos sur la période, puis version la plus récente.
  - Le nombre de documents concordants est compté (`corroborated_by`).
  - Tout désaccord est publié : `conflict` (deux valeurs VERIFIED) ou `discrepancy`.
  - État actuel : 60 conflits et 182 identités en échec. Exemple : ASSAD 2024, états individuels contre un tableau du rapport annuel 2025.
- **Bug corrigé pendant la validation.** Pour un arrêté annuel, la « période précédente » pouvait être un semestriel (BIAT : 30/06/2025). La comparaison se fait désormais avec la même date un an plus tôt, et c'est testé. ROE BIAT 2025 = 385 264 / moyenne(2 367 818 ; 2 226 391) = 16,77 %, vérifié à la main.

## 4. Arabe (§3)

- **Diagnostic BTL.**
  - Le texte pypdf de Collector est en ordre logique avec des montants justes.
  - L'extraction locale de BoursaMind produisait un ordre visuel (années « 5202 », colonnes inversées).
  - Cause : BoursaMind rejetait le texte Collector marqué `ocr_review`.
  - Correction : texte Collector accepté pour `done` et `ocr_review` ; ré-indexation unique des documents `ocr_review` (pipeline `m03-3`).
- **Analyse arabe.**
  - Chiffres arabo-indiens et persans, séparateurs.
  - Codes إيراد/عبء/أصل/خصم/تعهد/مال ذاتي (PR/CH/AC/PA/HB/CP).
  - Mois arabes (جانفي…ديسمبر).
  - Unités ; repli des hamzas.
  - Colonnes datées par la date de clôture du document quand l'en-tête est illisible (`period_source=document`, 110 observations), avec corroboration : la colonne N-1 de 2025 égale les valeurs propres du document 2024.
- **Résultat.**
  - BTL : 86/86 VERIFIED sur l'échantillon, à partir du texte Collector réel (fixture `tests/fixtures/collector_btl_arabic.json`).
  - Questions arabes de l'évaluation : 3/3.
- **OCR arabe.**
  - Collector Pro local (Tesseract `ara+fra+eng`) lit le rapport d'auditeur scanné de BTL.
  - Côté BoursaMind, Tesseract local n'a pas `ara` : l'OCR arabe relève de Collector (§11).

## 5. Qwen : précision et évaluation (§4)

- **Réponses chiffrées par le moteur.** Une question qui nomme un émetteur et un indicateur (FR, AR ou EN) reçoit :
  - la valeur imprimée et son unité ;
  - le statut ;
  - le document, la page et la ligne imprimée citée ;
  - le périmètre déclaré.

  Ratios, évolutions et classements sont calculés par le moteur. Qwen ne calcule ni ne restitue de chiffre de mémoire. Sinon, Qwen répond sur des extraits filtrés (émetteur, période), et un nombre absent des extraits annule la réponse.
- **Questions non chiffrées.** Le classement favorise la prose.
- **Préfixes arabes.** « للبنك… » désigne bien l'émetteur.
- **Jeu d'évaluation** `tests/fixtures/collector_qa_eval.json`, exécuté par `python -m app.rag_backend.collector_eval` :
  - 38 questions sur 13 secteurs, 3 langues et les années 2023 à 2025 ;
  - types : chiffre, ratio, évolution, comparaison, piège, documentaire ;
  - chaque valeur attendue a été contrôlée contre la ligne imprimée citée dans `evidence`.

| Voie | Exactitude | Chiffres | Ratios / évolution / comparaison | Pièges | Documentaire | p50 / p95 |
|---|---|---|---|---|---|---|
| Qwen seul sur passages (avant) | 13/38 | 9/28 | 0/4 | 3/3 | 1/3 | 2,79 / 4,42 s |
| Pipeline M03 (moteur + Qwen) | **36/38** | **28/28** | **4/4** | **3/3** | 1/3 | 0,00 / 3,35 s |

- Les deux échecs sont des abstentions de Qwen (commissaires aux comptes de la STB 2024, stratégie de Poulina), alors que la recherche remonte les bons passages (rapport STB p.7, présentation PGH). C'est une abstention, pas une erreur.
- Aucune confusion de filiale : les questions sur « BNA Assurances » ne renvoient jamais les chiffres de BNA. Le PNB d'un assureur reçoit une abstention.

## 6. Latence (§5)

| Mesure (API locale, 60 recherches + 15 réponses, séquentiel) | Recherche p50 / p95 / p99 / max | Réponse p50 / p95 / p99 |
|---|---|---|
| Avant, pendant l'import (réconciliation 2 090/2 440) | 2,93 / 5,09 / 5,88 / 10,18 s | 3,68 / 6,84 / 23,28 s |
| Après, worker au repos (rattrapé) | 0,69 / 0,91 / 1,24 / 2,31 s | 0,01 / 1,73 / 3,57 s |
| Après, pendant l'import | non mesuré : aucun import depuis 14:33 (worker à jour, scrutation OK) | non mesuré |

0 erreur dans toutes les mesures. Les mesures « avant » et « après repos » ne sont pas prises dans les mêmes conditions de
charge : le gain pendant l'import n'est pas encore prouvé par une mesure. Le benchmark (`latency/bench.py`) attend
la prochaine activité du worker pour mesurer avec la même charge. Les questions chiffrées du benchmark sont désormais servies par
le moteur sans LLM, ce qui explique la réponse p50 de 0,01 s.

- **Décomposition avant** : attente du verrou p50 1,70 s ; réouverture de vue froide 1,37 s (contre 0,011 s sur vue chaude) ; embedding de la question 0,066 s.
- **Mesures prises.**
  - Catalogue en WAL : les lecteurs ne sont jamais bloqués par le worker.
  - Vue Chroma chaude (`StoreReader`), rouverte seulement si l'empreinte du store change.
  - Priorité interactive : un lecteur signale son activité ; le worker attend, avant chaque lot d'embeddings, au plus `BOURSAMIND_INTERACTIVE_WAIT` secondes (30 par défaut).
  - Lots configurables (`BOURSAMIND_EMBED_BATCH`, 32 par défaut).
  - Questions chiffrées servies sans LLM.
- **Choix d'architecture.** Ollama sert un seul modèle d'embedding pour le worker et les lecteurs. La séparation ingestion/requêtes est assurée par la priorité entre lots, plutôt que par un second processus d'écriture, ce qui garde un seul worker. L'intégrité est inchangée : écritures toujours sous verrou exclusif.

## 7. Synchronisation (§6) — état réel

- **Réconciliation terminée** : 2 440/2 440, `completed=1` le 2026-12-09 à 13:25:19 UTC, sans redémarrage de l'import.
- **Nouveaux événements traités ensuite.** Le curseur passe de 42 973 (inventaire) à 44 693 (14:32), puis 44 777 (14:40). Dernier succès à 13:40 UTC, aucune erreur.
- **Catalogue** : 2 455 publiés, 15 retirés (exclusions définitives Collector), 5 en quarantaine `insufficient_text` (flux RSS et sitemaps INS, lilas.com.tn : pas de texte). 0 échec compté.
- **Corpus** : 94 504 chunks dans `collector-corpus` (77 273 le matin). Aucun ré-embedding inutile : les documents inchangés sont validés par métadonnées et recherche Chroma.
- **Patch différé.** `M03F-collector-sync-reader` a été appliqué au redémarrage propre de 14:08, fait par l'utilisateur via `start-collector-watch.ps1`, puis supprimé.
- **Robustesse.**
  - La signature de réconciliation ne dépend plus du checkpoint.
  - Les quarantaines transitoires sont retentées à chaque cycle.
  - La boucle `watch` survit à une erreur de comptabilité d'erreur.
  - Un seul worker : `9828`, lanceur `.venv` et son enfant `46308`.
  - Checkpoint et vecteurs préservés.
- **Supervision** : `GET /ai/collector/status` (curseur, statuts, réconciliation, activité, date de la base financière).
- **Incident causé par moi, 12:22.** Mon script de lecture (`dump.py`) gardait un curseur ouvert sur le catalogue. Le commit du worker a échoué (`database is locked`) et sa gestion d'erreur a relevé la même erreur : le worker s'est arrêté.
  - Corrections : catalogue en WAL, boucle durcie, lecteurs qui font `fetchall()` puis `close()`.
  - L'utilisateur a relancé le worker après explication. Aucune donnée perdue : checkpoint et réconciliation repris.

## 8. API `/ai/collector` (§7, Swagger `/docs`)

`status`, `stats`, `issuers`, `documents`, `search` (recherche documentaire), `answer` (Q&R citée), `financials/coverage`, `financials/{code}` (indicateurs et ratios), `financials/{code}/history`, `financials/{code}/statements`, `financials/compare`, `financials/search` (recherche financière), `financials/inconsistencies`, `sectors/{secteur}`, `reports/analyze` (tous secteurs, position sectorielle).

Les routes bancaires spécifiques (`banks/*`) sont remplacées. Les 15 routes ont été appelées sur la base réelle : 200, et 404 pour un secteur ou un émetteur inconnu.

## 9. Tests et validation réelle (§9)

- BoursaMind : `pytest` 200 réussis, 3 ignorés (opt-in), 0 échec. Nouveaux tests :
  - arabe BTL ;
  - profils ;
  - corroboration et conflits ;
  - semestriel ≠ période précédente ;
  - réponses moteur FR/EN/AR ;
  - préfixes arabes ;
  - WAL, priorité interactive, rafraîchissement `ocr_review`, `StoreReader`.
- Validations réelles :
  - évaluation des 38 questions (§5) ;
  - 15 routes API ;
  - analyse de rapport SFBT 2025 consolidé (21 indicateurs, ratios VERIFIED, 3,7 s) ;
  - comparaison BIAT / BNA / Amen ;
  - réponse arabe BTL citée (`btl_efd311225.pdf` p.3).
- Collector Pro local : 35 tests dans l'image `collector-pro-local:m03`, dont l'OCR réel et l'intégration HTTP.

## 10. Fichiers

- **Ajoutés** :
  - `app/rag_backend/financial_statements.py` (renommé depuis `bank_statements.py`, `git mv`) ;
  - `app/rag_backend/financial_answers.py`, `app/rag_backend/collector_eval.py` ;
  - `config/financial_concepts.json`, `config/issuers.json` ;
  - `tests/test_financial_statements.py` (renommé depuis `test_bank_statements.py`) ;
  - `tests/fixtures/collector_btl_arabic.json`, `tests/fixtures/collector_qa_eval.json`.
- **Modifiés** :
  - `app/ingestion/{collector_financials,collector_sync,ingestion_catalog}.py` ;
  - `app/rag_backend/{collector_api,collector_rag,issuers}.py`, `app/vector_store.py` ;
  - `README.md` ;
  - `tests/test_collector_{m03,rag,sync}.py`, `tests/test_vector_store.py`.
- **Supprimés** : `docs/pending/M03F-collector-sync-reader.patch` (appliqué), `BankFinancials` et les routes `banks/*` (remplacés, sans doublon).
- **Collector Pro** : `app/extract.py`, `app/config.py`, `Dockerfile`, `.env.example`, `tests/test_http_integration.py`, `tests/test_extract.py` (nouveau).

## 11. Collector Pro — séparation des problèmes (§11)

| Origine | Problème | État |
|---|---|---|
| Collector | Pages sans couche texte (PDF scannés), glyphes non mappés ou formes de présentation : texte vide ou `needs_ocr` (82 PDF en production) ; texte douteux `ocr_review` (42). | Corrigé en local : OCR `pdftoppm` + Tesseract `ara+fra+eng` par page, budget par document, moteur noté par page (`text-layer`/`ocr`/`sheet`), commande `--requeue needs_ocr ocr_review`. Non déployé : à faire lors de la migration. |
| Collector | Image Docker : construction Playwright cassée (`libatomic1` manquant). | Corrigé en local. |
| Collector | Deux lignées divergentes : `D:/BoursaMind/collector_pro` (production, OCR et `ocr_review`) et `workspace/Collector-Pro` (XLSX, sans OCR). | Documenté ; à réconcilier avant déploiement. |
| BoursaMind | Texte Collector `ocr_review` rejeté, donc extraction locale en ordre visuel (BTL). | Corrigé (`m03-3`). |
| BoursaMind | Lecteurs bloqués par le verrou du worker ; curseurs ouverts sur le catalogue. | Corrigé (WAL, vue chaude, priorité, `fetchall`/`close`). |
| Communication | Le statut d'extraction Collector (`done`/`ocr_review`/`needs_ocr`) n'était pas interprété de la même façon des deux côtés. | Contrat aligné (`COLLECTOR_TEXT`), test d'intégration sur la sortie réelle du conteneur Collector (fixture BTL). |
| Communication | Tunnel SSH `127.0.0.1:18481`. | Supervisé ; `/health` OK. |

## 12. État git

- BoursaMind : `main`, commit local `9d3413d`. Aucun secret, base ou modèle versionné.
- Collector Pro : `codex/m03-extraction-quality`, commit local `a4ff8dc`.
- Aucun push, aucun déploiement, aucune migration GitHub/VPS commencée.

## 13. Limites restantes

- **Documents sans valeur exploitable.** 52 états et 28 rapports annuels donnent 0 observation : texte en ordre visuel de l'ancien corpus (BTL `efc`), tableaux multi-colonnes atypiques (Lloyd Vie), états IFRS d'assurance, scans sans texte (production Collector sans OCR).
- **Identités et conflits.** 182 identités échouent et 60 conflits sont publiés. Certaines valeurs EXTRACTED sont fausses, par exemple :
  - « chiffre d'affaires » Cellcom à l'échelle erronée ;
  - « résultat part du groupe » SFBT.

  Elles sont marquées EXTRACTED et exclues des ratios, mais restent visibles dans `line_items` et `metrics`.
- **Documentaire.** Qwen s'abstient sur 2 questions sur 3.
- **OCR arabe** : disponible seulement dans Collector Pro local, non déployé. Tesseract local de BoursaMind sans `ara`.
- **Latence pendant import** : pas de mesure « après » sous la même charge (aucun import depuis 14:33). La priorité agit entre deux lots d'embeddings. Un lot en cours (32 textes) n'est pas interrompu.
- **Exposition.** Les routes `/ai/collector` gardent le niveau d'accès des autres routes `/ai/*`. Leur exposition via la passerelle client reste à décider avec la migration.

## 14. Verdicts

- **M03 : PASS.** Moteur multi-secteur vérifié par identités comptables, arabe BTL résolu, réponses chiffrées déterministes (36/38 contre 13/38), API complète, incohérences publiées, tests verts.
- **SYNC.4 : PASS.**
  - Réconciliation terminée sans redémarrer l'import.
  - Événements postérieurs traités (42 973 → 44 777).
  - Patch différé appliqué à un arrêt propre.
  - Reprise, idempotence et absence de worker concurrent vérifiées.
  - Aucun document bloquant.
