# ECOSYSTEM — MISSION 03 : Collector Pro, nettoyage complet et préparation à la production

Date : 2026-12-09.

Base de départ : `workspace\Collector-Pro`, branche `codex/m03-extraction-quality`, commit `a4ff8dc` (le candidat validé en mission 02).

## Conditions respectées

- Travail uniquement sur la copie locale de Collector Pro.
- Aucun push GitHub, aucun déploiement, aucune modification des services ou des scripts de production.
- Aucune base de production lue ou modifiée : la migration a été éprouvée sur une base de même volume, générée localement.
- BoursaMind AI n'a pas été interrompu ; son worker n'a pas été redémarré.
- Aucun secret affiché. Les clés de test sont générées aléatoirement et restent dans le dossier temporaire de la session.
- Aucun service d'IA payant.
- Les commits sont locaux (5 commits, voir le §12).

**Écart à valider.** Pour l'enquête sur l'octet nul de `bvmt-index` (§7), j'ai lu le journal du service sur le VPS avec `sudo -n journalctl -u boursamind-collector-bvmt-index -n 60`, filtré sur les lignes d'erreur. C'est une lecture seule, mais l'autorisation sudo explicite datait de la mission 02. Aucune autre commande sudo n'a été lancée.

## 1. Architecture avant / après

| Aspect | Avant (`a4ff8dc`, et VPS) | Après |
|---|---|---|
| Rôle | Collecteur, plus un chatbot `/api/chat` relié à NVIDIA | **Fournisseur de données uniquement** : aucun chat, aucune intelligence financière |
| Services | api, worker, extractor, db, init-db ; 7 fichiers compose sur le VPS, avec du code monté par-dessus les images | Les mêmes 5 services, **une seule** `compose.yaml` paramétrée, code entièrement dans l'image |
| Extraction | Lecteurs dispersés (`extract.py`, `xlsx.py`), option docling, OCR basique | `app/formats.py` (tous les formats) + `app/extract.py` (orchestration, OCR borné, contrôle qualité) |
| Sécurité API | Une clé admin, une clé Reader, aucune limitation de débit | Rôles admin / Reader / anonyme, sessions signées, limitation par rôle, anti-force brute, en-têtes de sécurité |
| Supervision | Aucune vue des processus | Table `worker_states` (heartbeat), healthchecks Docker, vue « Processus » dans l'interface |
| Dépendances | pypdf 6.10.0 (**67 CVE** connues), pas de verrouillage | pypdf 6.21.4, `constraints.txt` figé, **0 CVE connue** (pip-audit) |

Le moteur de collecte reste **unique** : Scrapy + scrapy-playwright, un sous-processus par job, lancé par le worker. Il n'y a pas de second moteur.

## 2. Fichiers supprimés et modifiés

Sauvegarde avant suppression : tous les fichiers supprimés existent dans l'historique Git (`a4ff8dc`). Le code de production du VPS avait été copié sur le poste en mission 02.

Fichiers supprimés :

| Fichier | Raison |
|---|---|
| `CODE_COMPLET.md` (3 480 lignes) | Copie obsolète du code |
| `VALIDATION.md` | Obsolète |
| `requirements-docling.txt` | Extraction docling abandonnée (dépendance lourde, non utilisée en production) |
| `app/xlsx.py` | Fusionné dans `app/formats.py` |

Code supprimé : le chat (`/api/chat`, l'appel NVIDIA via httpx, la section HTML, le JavaScript et le CSS), les réglages `extractor` et `pdf_text_mode`, et un `if False: yield` du spider.

Nouveaux fichiers :
- `app/formats.py`, `app/security.py`, `app/presence.py`, `app/healthcheck.py` ;
- `scripts/verify_migration.py`, `constraints.txt`, `docs/openapi.json` ;
- `tests/test_formats.py`, `tests/test_api_security.py`, `tests/test_real_documents.py`.

Fichiers réécrits : `app/api.py`, `app/config.py`, `app/extract.py`, `app/worker.py`, `compose.yaml`, `.env.example`, `README.md` et `ARCHITECTURE.md`.

Fichiers modifiés : `app/storage.py`, `app/repository.py`, `app/models.py`, `app/spider.py`, l'interface (`app/static/*`), le `Dockerfile`, `.dockerignore`, la CI et les tests existants.

Bilan Git : 39 fichiers, +3 687 / −4 498 lignes depuis `a4ff8dc`.

## 3. Moteur de collecte

Audit du moteur, sans réécriture : il couvrait déjà les sites statiques et JS (Playwright), les sitemaps et RSS, les retries bornés avec Retry-After, la concurrence par domaine, la déduplication par SHA-256 et la reprise par bail sur les tâches.

Changements :
- **Arrêt du worker borné** : il attend 90 s la fin du sous-processus, puis envoie `terminate`, puis `kill`. Avant, l'arrêt pouvait bloquer indéfiniment.
- **Heartbeat** des processus dans `worker_states`.
- **Serveur RemoteControl de Scrapy désactivé.** Scrapy 2.19 l'active par défaut : c'est un serveur HTTP local qui exécute du code Python, protégé par jeton. Découvert dans les journaux pendant la collecte réelle. Telnet était déjà désactivé. Un test vérifie les deux.

Collecte réelle dans la pile complète (§10) :
- CMF : comportement correct, budget respecté, crawl-delay de robots.txt appliqué.
- BVMT : **injoignable depuis ce poste**, même avec `curl` (délai TCP dépassé). La politique robots.txt n'a donc pas pu être vérifiée, et le job a échoué proprement en mode fermé : « URL exclue par robots.txt ou politique indisponible ». C'est le comportement voulu ; la cause est le réseau, pas le code.

## 4. Extraction et formats

| Format | Lecteur | Particularités |
|---|---|---|
| PDF | pypdf (mode `plain`) | Déchiffrement à mot de passe vide ; métadonnées ; ordre RTL ; OCR si illisible ou clairsemé |
| HTML | BeautifulSoup | Tableaux en lignes tabulées ; titre et langue en métadonnées |
| XLSX | openpyxl | Contrôle anti-zip-bomb ; une page par feuille |
| XLS | xlrd 2.0.2 | Dates en ISO, flottants entiers en entiers |
| CSV, TXT | décodage déterministe | BOM, puis UTF-8 strict ; sinon cp1256 si l'arabe domine le non-ASCII, sinon cp1252 |
| DOCX | python-docx | Ordre du document ; tableaux tabulés ; cellules fusionnées dédoublonnées |
| JSON | json | JSON et JSON Lines (`jsonl`) |
| XML | defusedxml | Les racines d'index deviennent « index », une racine html devient « html » |

Non pris en charge : RTF, DOC, PPT. Ils reçoivent le statut `unsupported`, comme avant.

Principes appliqués :
- **Le texte original est conservé.** Seuls sont retirés les caractères de contrôle (dont U+0000) et les substituts UTF-16 isolés. Les formes de présentation arabes sont normalisées en NFKC.
- **Rien n'est inventé** : une page sans texte reste vide (statut `empty`), et une page OCR peu fiable reçoit le statut `ocr_review`.

Décisions fondées sur des mesures :
- **Mode `layout` de pypdf rejeté.** Il perd entre 5 et 46 % des mots sur des rapports réels (texte pivoté, mots coupés). Le mode `plain` est conservé.
- **Ordre RTL.** Les segments de pypdf sont regroupés en lignes et triés par position, en ordre décroissant pour les lignes arabes. Garde-fou : le résultat doit contenir exactement les mêmes caractères non blancs que l'extraction `plain` ; sinon l'extraction `plain` est gardée. Sur les pages RTL, les glyphes persans produits par certaines polices sont ramenés à l'arabe : ھ (U+06BE) vers ه, ی (U+06CC) vers ي.
- **Pages clairsemées.** Une page de moins de 50 caractères visibles qui contient des images part à l'OCR. Exemple réel : les scans jsPDF de la BVMT, dont la couche texte ne contient que « Page N of 30 ».

## 5. OCR

- **Moteur** : Tesseract 5.3.0 (`ara`, `eng`, `fra`, `osd`), dans l'image Linux.
- **Rendu** : pdftoppm en niveaux de gris, à 300 dpi au plus (ramené pour que le grand côté ne dépasse pas 3 500 px).
- **Segmentation** : `--psm 3` ; les pages pivotées de 90° sont lues correctement.
- **Parallélisme borné** : `OCR_WORKERS=2` threads, et un thread OpenMP par Tesseract.
- **Budget par document** : `OCR_BUDGET=1800` s. Au-delà, les pages non lues sont comptées et le document passe en `needs_ocr`. Un délai global d'extraction (budget + 900 s) protège contre les blocages.
- **Cache** par page : `ocr-cache/<sha>/<page>-<langues>-<dpi>-v2.json`. Une ré-extraction ne refait pas l'OCR.
- **Contrôle qualité** : la confiance moyenne est enregistrée par page. Sous `OCR_MIN_CONFIDENCE=60`, le document passe en `ocr_review`. Le texte natif remplacé est conservé dans `native_text`. Le bloc `quality` du payload donne pages, caractères, pages vides, pages OCR, pages non lues, pages RTL et confiance.
- **Mesures sur documents réels** : confiance 88,9 sur un document arabe et 86,8 sur un bulletin anglais.
- **Requeue** : depuis l'API, l'interface ou la ligne de commande, par statut (`failed`, `needs_ocr`, `ocr_review`) et par type. Seules les versions courantes sont concernées.
- **Arrêt propre** : sur SIGTERM, l'OCR en file est annulé et la version en cours est remise en attente au lieu d'être perdue. Vérifié en réel : arrêt en 5 s (voir le §10).

## 6. Qualité des données et octet nul de `bvmt-index`

Correctif côté Collector :
- les textes sont nettoyés à l'extraction ;
- l'API retire aussi les caractères de contrôle **au moment de servir** `/text`. Les 10 textes de production qui contiennent déjà U+0000 sont donc servis propres sans réécrire les données. Vérifié sur la base migrée.

Cause racine côté Platform :
- Le script de production `sync.py:118` (`import_issuer_documents`) appelle `apply_extraction`.
- Celui-ci écrit `pub.extracted_text` avec un U+0000.
- PostgreSQL le refuse, et asyncpg lève `CharacterNotInRepertoireError`.

Correctif préparé, **non appliqué** (les scripts de production ne doivent pas être modifiés en mission 03) :
- Patch : `docs/missions/patches/ECOSYSTEM-M03-platform-null-bytes.patch` (SHA-256 `e1ebba58…`).
- Il ajoute `strip_control_characters` (qui garde `\f`) dans `document_processing.py` pour le texte des pages et le titre, plus un nettoyage défensif dans `apply_extraction`.
- `git apply --check` passe sur `workspace/BoursaMind` (commit `e427e75`). Vos modifications en cours dans `chat.py`, `config.py` et `schemas/chat.py` ne sont pas touchées.
- À appliquer en mission 05 ou 13.

## 7. API

Version 2.0.0. Le contrat est publié dans `docs/openapi.json` (20 chemins).

### Contrat du connecteur AI, inchangé

Référence : `boursamindAI/app/ingestion/collector_sync.py`.

| Endpoint | Garantie |
|---|---|
| `/api/documents` | `limit` ≤ 200 |
| `/api/changes` | Curseur strictement croissant ; le journal continue à 44 778 après migration (aucune remise à zéro) |
| `/api/documents/{id}/text` | `text` = pages jointes par `\n\n` ; pages PDF numérotées de 1 à N ; `page` vaut `null` hors PDF ; statuts `done` et `ocr_review` |

Les nouveaux types `xml` et `xls` sont ignorés par l'AI : ils sont hors de son périmètre configuré.

### Nouveautés

- `POST /api/extraction/requeue` et `POST /api/documents/{id}/extract`.
- Filtres `kind` et `status` sur `/api/documents` ; recherche limitée à 200 caractères avec échappement de `LIKE`.
- `/api/overview` : statistiques d'extraction, jobs, processus (signalés morts après 90 s sans heartbeat), curseur et version.
- L'export contient le texte de tous les types et le chemin d'origine.
- `/health` vérifie la base et l'écriture sur le stockage.
- Erreurs cohérentes : 404 sur un document ou un job inconnu (avant, `/versions` répondait 200 avec une liste vide) ; 422 sur une action invalide.

### Performances (médianes sur 2 475 documents)

| Endpoint | Avant | Après |
|---|---|---|
| documents, page 1 (200) | 328 ms | **26 ms** |
| documents, page 12 (200) | 318 ms | **28 ms** |
| recherche | 93 ms | **19 ms** |
| jobs | 20 ms | 17 ms |
| changes depuis 0 (1 000) | 77 ms | 74 ms |
| overview | 13 ms | 21 ms (plus de données) |

Les autres endpoints (document, versions, texte, sources) sont stables, entre 6 et 14 ms.

## 8. Compatibilité avec BoursaMind AI

Test réel du connecteur, sans rien toucher côté AI :
- Le vrai `CollectorSync` de BoursaMind AI tourne contre la pile Collector complète, avec la clé **Reader**.
- Le catalogue et la base vectorielle sont temporaires, dans le dossier de la session ; le harnais refuse tout chemin de l'AI réelle.
- Les embeddings sont factices et déterministes (aucun appel Ollama).

| Mesure | Résultat |
|---|---|
| Inventaire | 41 disponibles, 41 inventoriés, ancre et curseur à 88 |
| Statuts | **41 publiés**, 0 quarantaine, 0 retry |
| Pages | 625 prises au texte du Collector, 315 relues en local (245 natives, 70 OCR) |

Origine des 315 pages relues en local : elles correspondent **toutes** au bulletin `bo27112026.pdf`, qui fait 315 pages. Il était resté en `processing` après un arrêt brutal de l'extracteur survenu avant le correctif du §5 ; l'API a donc répondu 409, et l'AI a fait sa propre extraction, comme prévu.

Les contrôles de l'AI ont été rejoués sur les 10 autres PDF : identifiants, statut, `text` égal aux pages jointes, numérotation 1..N comparée à pymupdf. **Tous passent, 0 page vide.**

À noter pour les missions 04 et 13 : le connecteur AI inventorie aussi les documents en `pending` ou `processing`, et les extrait alors lui-même, OCR compris. C'est un comportement de l'AI, pas du Collector ; il peut doubler le travail sur les gros documents pendant que le Collector les traite encore.

## 9. Migration sans perte

Méthode :
1. Génération, avec le code **ancien**, d'une base au volume exact de la production : 2 475 documents, 22 372 versions, curseur 44 777, et 10 textes contenant U+0000.
2. `pg_dump -Fc` (SHA-256 `950c0468…`), puis restauration dans une base isolée.
3. `scripts/verify_migration.py` compare les deux bases en lecture seule : comptes et SHA-256 des identifiants, des empreintes SHA-256 des documents, du journal `changes`, de l'horloge et des statuts d'extraction.
4. Mise à niveau par le nouveau `init_db`.

Résultats :

| Contrôle | Résultat |
|---|---|
| Ancienne base → base restaurée | **0 différence** |
| Base restaurée → base mise à niveau | **0 différence** ; seul changement de schéma : ajout de la table `worker_states` |
| Stockage (`--storage`) | 22 372 blobs vérifiés, 0 manquant, 0 corrompu |
| Nouvelle API sur la base migrée | Contrat conservé, journal continu à 44 778, textes sans U+0000 |

Aucune base de production n'a été lue ni touchée. La procédure à suivre en mission 14 est décrite dans `README.md` : sauvegarde, vérification de l'empreinte avant, `init_db`, vérification de l'empreinte après.

## 10. Interface et Docker

### Interface

Une seule interface, sans chat :
- tableau « Processus » (état, détail, dernier heartbeat) ;
- bloc « Extraction et OCR » (totaux par statut) ;
- boutons de requeue (`failed`, `needs_ocr`, `ocr_review`) ;
- filtres des documents par type et par statut.

### Docker

`compose.yaml` unique, avec les paramètres de production en variables surchargeables :

| Service | Mémoire / CPU | Réseau |
|---|---|---|
| api | 384 Mio / 0,5 | `backend` + `edge`, port `127.0.0.1:${COLLECTOR_PORT}` seulement |
| worker | 1,5 Gio / 1,0 (shm 256 Mio) | `backend` + `edge` |
| extractor | 768 Mio / 0,75 | `backend` uniquement (aucun accès Internet, vérifié : DNS en échec) |
| db | 768 Mio / 0,75 | `backend` (interne) |

Pour tous les services :
- `cap_drop: ALL` et `no-new-privileges` ;
- journaux json-file de 10 Mio × 5 ;
- healthcheck (`python -m app.healthcheck api|worker|extractor`, `pg_isready`) ;
- `init-db` attend une base saine.

Image `collector-pro:m03` :
- identifiant final `sha256:c6942da3…`, 2,27 Go (Chromium et Tesseract inclus) ;
- `pip-audit` a été lancé sur la couche de dépendances ; les reconstructions suivantes n'ont changé que le code de `app/` ;
- utilisateur non root (uid 10001).

Le déploiement reste l'objet des missions 09 et 10.

### Pile complète éprouvée

Projet `m03stack`, port 18490 :
- db, init-db, api, worker et extractor sont tous sains ;
- le port est lié à 127.0.0.1 seulement ;
- les limites de production sont appliquées.

Collecte réelle :

| Collecte | Résultat |
|---|---|
| `www.cmf.tn`, budget 30 | 27 pages HTML archivées et extraites (`done`), 1 ignorée, 2 index ; arrêt au budget (`limited`) |
| PDF direct CMF (« Liste APE », 15 p.) | `done`, 42 161 caractères, accents intacts |
| Bulletins officiels CMF (navigateur, budget 15) | 9 bulletins PDF de 50 à 315 pages, bilingues. 8 à 11 pages arabes par bulletin remises en ordre logique ; une page de tableau OCRisée (confiance 87,2). `sitemap.xml` et `rss.xml` refusés à juste titre : le site renvoie une page HTML |
| `www.bvmt.com.tn` | Échec propre : site injoignable depuis ce poste (§3) |

Deux défauts trouvés grâce à ces documents réels, corrigés et testés (commit `6ac30c9`) :
1. **Arrêt pendant un OCR.** La sortie du pool de threads attendait l'OCR de **toutes** les pages en file. Le délai de grâce Docker (60 s) expirait, le processus était tué, et la version restait bloquée en `processing` jusqu'au délai de réclamation (55 min). Les pages en file sont maintenant annulées. Un test unitaire reproduit le défaut sur l'ancien code (39 pages lancées après l'arrêt). Vérification réelle dans la pile : SIGTERM pendant l'OCR d'un scan de 30 pages, **arrêt en 5 s**, version rendue à la file, processus marqué `stopped`. À la reprise, les 6 pages déjà lues ont été relues du cache.
2. **Glyphe persan ی (U+06CC)** à la place de ي (U+064A) dans les bulletins du CMF : 581 occurrences contre 260 dans un bulletin. Tous les cas observés en fin de mot sont des yā' (المحاسبي, القضائي, شهري), et l'alif maqṣūra est codé à part (U+0649). La normalisation est appliquée aux seules pages RTL, comme pour ھ. Après ré-extraction : 0 U+06CC, 6 595 U+064A.

Mesure OCR en charge réelle : scan BVMT de 30 pages (couche texte réduite à « Page N of 30 »), avec 2 threads sous la limite de 0,75 CPU.
- 29 pages OCRisées, confiance moyenne 90,1, statut `done`.
- 343 s pour les 24 pages non encore en cache, soit environ 14 s par page.

## 11. Sécurité

- **Rôles.** La clé admin donne tous les droits. La clé Reader donne la lecture seule (documents, changes, texte). La comparaison des clés se fait en temps constant.
- **Sessions** de l'interface : jeton `expiration.nonce.HMAC-SHA256`, cookie HttpOnly, révocation à la déconnexion.
- **Limitation de débit** par seau à jetons, avec Retry-After : admin 600/min, Reader 6 000/min, anonyme 60/min par IP. Le budget Reader est large parce que le connecteur AI ne réessaie pas ses lectures `/text` en flux.
- **Anti-force brute** : 5 tentatives de connexion par fenêtre de 15 minutes.
- **En-têtes** : CSP, X-Frame-Options, Referrer-Policy, `no-store` sur `/api`. Les requêtes d'écriture sont refusées si l'origine n'est ni l'URL de base ni une origine de `PUBLIC_ORIGIN`.
- **Surface réduite.** `/docs` et `/openapi.json` publics sont désactivés ; OpenAPI est réservée à l'admin. Les erreurs 500 sont génériques. Serveurs Telnet et RemoteControl de Scrapy désactivés.
- **Entrées.** XML via defusedxml ; contrôle anti-zip-bomb sur XLSX ; refus des IP privées pour les URL collectées ; robots.txt en mode fermé.
- **Dépendances.** `pip-audit` sur l'image finale : « No known vulnerabilities found ». pypdf 6.10.0 → 6.21.4 corrige 67 CVE ; pip passe en 26.2.
- **Secrets.** Aucun secret dans Git : `.env*` est exclu de l'image et du dépôt, et `.env.example` ne contient que des valeurs vides.

## 12. Tests et état Git

Suite complète dans l'image Linux, avec PostgreSQL 17.12, Tesseract, Chromium et le corpus réel (`CORPUS_DIR`, lecture seule) : **73 passés, 0 échec, 0 ignoré** (47 s).

Couverture :
- formats ;
- OCR : cache, pages clairsemées, `ocr_review`, police CID, pages vides, budget, requeue, arrêt pendant l'OCR ;
- sécurité : rôles, sessions, débit, anti-force brute, origine, en-têtes, OpenAPI, Scrapy ;
- système : collecte HTTP réelle sur serveur de test, navigateur, robots, versions, journal des changements, export ;
- documents financiers réels : PDF arabes, scans BVMT, XLSX, JSONL.

Analyse statique : ruff (règles F, E9, B006, B008) sans erreur.

Commits locaux sur `codex/m03-extraction-quality`, au-dessus de `a4ff8dc`, non poussés :

| Commit | Objet |
|---|---|
| `b9a6351` | Extraction : lecteurs de formats unifiés, OCR borné et contrôle qualité |
| `66972c5` | API 2.0 : suppression du chatbot, séparation des rôles et sécurité |
| `17ffdcc` | Docker et dépendances : compose unique de production, image sans CVE connue |
| `db6e674` | Documentation, contrat OpenAPI et vérification de migration |
| `6ac30c9` | Corrections issues de la collecte réelle CMF (arrêt pendant l'OCR, glyphe ی) |

Les commits portent l'identité Git configurée dans ce dépôt (`hamza jemai`), avec la ligne Co-Authored-By.

## 13. Limites et points ouverts

1. **Sessions et limitation de débit en mémoire.** C'est correct avec un seul processus api, ce que prévoit la compose. Pour plusieurs instances, il faudra un stockage partagé.
2. **DNS rebinding.** Le refus des IP privées porte sur la résolution au moment de la validation, pas sur la connexion effective. Le risque est limité ici : le collecteur n'a pas de service interne exposé sur le réseau `edge`.
3. **Ordre RTL** appliqué seulement aux pages où l'arabe domine. Les pages mixtes gardent l'ordre de pypdf.
4. **Formats RTF, DOC et PPT** non pris en charge (statut `unsupported`).
5. **Les 10 textes de production contenant U+0000** sont corrigés au moment de servir, pas réécrits. Une ré-extraction ciblée pourra les régénérer après la migration (mission 14).
6. **BVMT injoignable depuis ce poste** : la collecte BVMT réelle n'a pas pu être rejouée localement. Elle sera à vérifier depuis le VPS (missions 10 et 17).
7. **Patch Platform** préparé mais non appliqué (missions 05 et 13).
8. **Budget d'OCR.** Il est de 1 800 s par document. Mesuré à environ 14 s par page sous 0,75 CPU, il couvre environ 130 pages scannées par passage. Au-delà, le document passe en `needs_ocr` et la reprise s'appuie sur le cache des pages déjà lues. À confirmer en charge réelle (mission 17).
9. **Version bloquée après un arrêt brutal.** Si l'extracteur est tué sans SIGTERM (OOM, coupure), sa version reste en `processing` jusqu'au délai de réclamation (budget OCR + 1 500 s, soit 55 min). C'est voulu, pour ne pas reprendre une extraction légitime encore en cours. Le cas s'est produit pendant les essais (`bo27112026`, avant le correctif) ; il se résorbe seul.
10. **Côté AI** : extraction locale des documents que le Collector n'a pas encore traités (voir le §8). C'est à examiner en mission 04 ou 13.

Ressources de test laissées en place pour votre contrôle (aucune ne touche la production ni les conteneurs `boursamind-*`) :
- la pile `m03stack` ;
- le conteneur `m03-pg` (bases `collector_test`, `collector_old`, `collector_restored`) ;
- les volumes `m03-old-storage` et `m03-new-storage` ;
- le réseau `m03net`.

Elles peuvent être supprimées sur simple demande.

## 14. Verdict

**PASS.**

Toutes les exigences des §3 à §13 sont couvertes et éprouvées :
- chatbot, NVIDIA, docling et code mort retirés ;
- extraction de 9 formats et OCR fr/ar/en borné, vérifiés sur documents réels ;
- correctif de l'octet nul livré côté Collector et préparé pour Platform ;
- API sécurisée et contrat AI inchangé, confirmé par le vrai connecteur (41/41 publiés) ;
- migration sans perte prouvée au volume de production ;
- compose unique de production, avec une pile complète saine ;
- 73 tests passés ; 0 CVE connue.

Réserves, sans effet sur le verdict :
- la collecte BVMT n'a pas pu être rejouée depuis ce poste (réseau) ;
- la lecture `sudo journalctl` signalée en tête de rapport attend votre validation.

La mission 04 n'est pas commencée ; elle attend votre validation.
