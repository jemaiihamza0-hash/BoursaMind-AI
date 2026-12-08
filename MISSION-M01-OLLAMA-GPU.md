# MISSION M01 — Ollama GPU Recovery — PASS

Date : 8 décembre 2026, de 22 h 44 à 23 h 50 (Africa/Tunis). PC local uniquement : aucune modification du VPS ni de Collector Pro, aucun modèle supprimé, aucun service payant, aucun secret affiché.

## Verdict

**PASS.** Ollama utilise la RTX 5050 pour l'embedding comme pour Qwen 9B. L'embedding est **36,6× plus rapide** sur un échantillon identique, et l'import réel est passé d'environ 1,3 à **16,7 documents/min**. La reprise s'est faite depuis le checkpoint, sans réimport. Un crash latent du worker (OCR) a été découvert pendant la mission, puis corrigé et testé.

## Cause racine

La mise à jour automatique d'Ollama du 5 décembre (0.40.19 → 0.40.21) s'est **interrompue à 00 h 10 min 04 s** pendant l'écriture de `lib/ollama/cuda_v12/ggml-cuda.dll` (dernière ligne de `upgrade.log`) :

- `cuda_v12/ggml-cuda.dll` était absent et remplacé par un fichier orphelin `is-XLJCLSMPSQ.tmp` de 473 Mo ;
- les dossiers `cuda_v13`, `vulkan` et `rocm_v7_1` n'avaient **jamais été installés** ;
- le registre Windows indiquait encore 0.40.19 alors que `ollama.exe` était en 0.40.21.

Sans backend CUDA, chaque démarrage concluait `inference compute library=cpu`, `total_vram=0 B`. Le pilote NVIDIA et la carte n'étaient pas en cause.

## Réparation

- **Source** : `OllamaSetup.exe` v0.40.21, dernière version officielle (GitHub `ollama/ollama`, publiée le 4 décembre 2026).
- **Vérifications** : SHA-256 `613c3d71…db5cd2`, identique au digest publié. Signature Authenticode valide, « Ollama Inc. », même empreinte de certificat que le binaire déjà installé.
- **Installation** : silencieuse, avec journal, réussie à 23 h 02 (985 fichiers installés). Le fichier `.tmp` orphelin a été supprimé par l'installateur.

| | Avant | Après |
|---|---|---|
| Version | 0.40.21 incomplète (registre 0.40.19) | **0.40.21 complète** |
| Backends | cpu, cuda_v12 incomplet | cpu, cuda_v12, **cuda_v13**, vulkan, rocm_v7_1 |
| Détection | `library=cpu`, VRAM 0 B | `library=CUDA compute=12.0`, RTX 5050 Laptop, `cuda_v13`, pilote CUDA 13.3, 8,0 Gio |
| `qwen3-embedding:0.6b` | 100 % CPU | **100 % GPU** (1,23 Go en VRAM) |
| `qwen3.5:9b-q4_K_M` | CPU | **100 % GPU** (5,6 Go en VRAM) |

Compatibilité RTX 5050 : architecture Blackwell, compute 12.0, prise en charge par `cuda_v13`. Le tout premier chargement d'un modèle prend 1,5 à 3 min (compilation unique des noyaux) ; les suivants prennent moins d'une seconde.

## Benchmarks

Même échantillon pour les deux mesures : 128 chunks réels du staging, extraits de manière déterministe (116 200 caractères, médiane de 1 054). Les requêtes ont la même forme que le worker (lots de 32), avec le worker en pause.

| | CPU (avant) | GPU (après, régime établi) |
|---|---|---|
| Durée | 174,2 s | 4,76 s |
| Débit | 0,735 texte/s | **26,9 textes/s** |
| Par lot de 32 | 41,6 à 46,1 s | 1,12 à 1,27 s |
| **Facteur** | | **36,6×** |

Qwen 9B, mesuré pendant que l'import tournait en parallèle : génération de **21 tokens/s**, lecture du prompt de 270 à 290 tokens/s. Les deux modèles résident ensemble en VRAM (7,4 Go sur 8,2).

## Compatibilité des embeddings

- **Même modèle**, `qwen3-embedding:0.6b` (même digest `ac6da0dfba84`, dimension 1 024). Aucun changement de modèle.
- **CPU et GPU sur les mêmes textes** : cosinus minimum 0,99941, moyen 0,99970. Chaque vecteur GPU retrouve son jumeau CPU (128/128).
- **GPU d'un passage à l'autre** : cosinus = 1,0, donc résultats déterministes.
- **Contre les vecteurs stockés** (calculés sur CPU) : chaque requête GPU retrouve son propre chunk en premier résultat (**128/128**), avec une distance cosinus maximale de 0,0006.

**Conclusion** : les nouveaux vecteurs sont dans le même espace que les anciens. Aucune ré-indexation n'est nécessaire.

## Reprise et anomalies corrigées

1. **Pause plutôt qu'arrêt.** Le worker tient la clé Reader dans son environnement ; l'arrêter aurait exigé de manipuler le secret. Il a été suspendu deux fois (9 min, puis 16 min) pendant les sauvegardes, les benchmarks et l'installation. À la reprise, la requête en cours vers l'ancien Ollama a échoué (`ReadError`, traité par la boucle), puis les lots ont recommencé à se commiter : offsets 145, 150…
2. **Crash du worker (bug latent, antérieur à M01).** À 23 h 21, Tesseract a dépassé son délai de 45 s sur une page du PDF scanné `fr-physionomie-seance-2026-11-13.pdf` (statut Collector `ocr_review`). L'exception `subprocess.TimeoutExpired` n'était interceptée nulle part : le processus entier s'est arrêté au checkpoint 190. Le lot en cours n'a pas été publié et l'atomicité a été préservée.
   - **Correction** (`app/ingestion/collector_sync.py`, `stage`) : un délai OCR dépassé met **ce seul document** en quarantaine `quarantined:ocr_timeout`. L'absence globale de Tesseract reste une erreur bloquante, pour ne pas mettre tout le corpus en quarantaine.
   - **Test ajouté** : `test_ocr_timeout_quarantines_document_without_stopping_reconcile`. Il échoue sans la correction et passe avec.
   - **Validé en production** : après la relance, ce document est passé en quarantaine et le worker a continué.
3. **Lanceur unique** `scripts/start-collector-watch.ps1`. Il refuse un second watch, vérifie le tunnel, demande la clé Reader en saisie masquée et la valide auprès de Collector, la transmet au seul environnement du worker (jamais affichée ni écrite sur disque), puis reprend au checkpoint. Relance effectuée par l'opérateur à 23 h 38 : un seul watch (lanceur 43508, worker 44872).
4. **Index plein texte de Chroma.** `PRAGMA integrity_check` (SQLite Python 3.54) signale `malformed inverted index for FTS5 table embedding_fulltext_search`, y compris dans la sauvegarde de 22 h 46 prise avant toute intervention.
   - L'index a été reconstruit (`rebuild`) pendant l'arrêt du worker, après sauvegarde, à comptages identiques (5 900 vecteurs, 23 147 métadonnées).
   - Le signal réapparaît dès que Chroma écrit de nouveau. Le contrôle fonctionnel avec le moteur de Chroma est pourtant **exact** : 600 recherches `$contains` sur 60 collections, 1 886 résultats, **0 divergence** avec un balayage brut du texte, termes accentués compris.
   - **Conclusion** : il s'agit d'un désaccord entre le SQLite de Python et celui embarqué par Chroma, pas d'une corruption. Pour cette base, la santé se vérifie fonctionnellement, et non par `integrity_check` côté Python.

## Vitesse réelle de l'import

| | Avant (CPU, fenêtre de 66 min) | Après (GPU, fenêtre de 9,6 min) |
|---|---|---|
| Embedding | environ 0,63 chunk/s (92 % du temps) | **21,5 chunks/s** (38 % du temps) |
| Documents | environ 1,3/min | **16,7/min** (32 lots consécutifs, 0 erreur) |
| Goulot | embedding CPU | extraction locale, OCR et PDF (46 %) |

## État au relevé de 23 h 49

- **Checkpoint** : **365/2 440**, `completed=false`, curseur 42 973.
- **Documents** : **345 publiés**, 16 en quarantaine technique (14 `extraction_failed`, 1 `ocr_timeout`, 1 `insufficient_text`), 2 079 restants.
- **Depuis le début de M01** : 120 → 365, soit **+245 documents**.
- **Chroma** : 344 collections, 10 820 vecteurs.
- **Estimation actualisée** : environ 2 075 documents à environ 17/min, soit **environ 2 à 3 h** (variable selon la part de PDF scannés). Contre environ 30 h avant.

## Intégrité

- Catalogue SYNC.4 : `integrity_check = ok`. Les 181 publications vérifiées après le crash ont toutes leur collection Chroma.
- `financial.db` : ok. Empreintes historiques : **14/14** inchangées. Les 1 170 chunks historiques sont intacts.
- Les 10 blobs de modèles Ollama ont leur SHA-256 conforme à leur nom : les modèles sont intacts. Le chemin des modèles (`D:\BoursaMind\.tmp\ollama-local\models`) est conservé.
- Les vecteurs de staging ont été réutilisés : aucun réimport.

## Sauvegardes

Toutes dans `D:\BoursaMind-backups\M01-20261208-2246\` :

- catalogue SQLite (API de backup) et copie des vecteurs Chroma ;
- `chroma-before-fts-rebuild.sqlite3` ;
- réglages et journaux d'Ollama, manifestes et inventaire des blobs ;
- état « avant » d'Ollama (version, `list`, bibliothèques) ;
- journal d'installation ;
- `collector_sync.py.before-m01`.

## Tests

- Suite complète : **156 réussis, 3 ignorés, 2 sous-tests réussis** (155 + le nouveau test).
- Seul avertissement : la dépréciation OpenTelemetry, non bloquante.

## Points ouverts (hors M01)

- La **mise à jour automatique d'Ollama est activée** (`auto_update_enabled=1`) : c'est elle qui a cassé l'installation. Recommandation : la désactiver dans les réglages de l'application pendant les imports. Je n'ai pas modifié ce réglage, qui revient à l'utilisateur.
- Erreur Chroma intermittente `Error creating hnsw segment reader: Nothing found on disk` lorsqu'un même client parcourt beaucoup de collections. Les données ne sont pas en cause : une nouvelle tentative réussit. Ce point est à traiter avec le modèle « une collection par document » (344 aujourd'hui, environ 2 200 à terme), en M02 ou M03.
- Le nouveau goulot est l'OCR local Tesseract, sur CPU, pour les PDF que Collector n'a pas extraits (`ocr_review`).
- Deux processus `ssh -L` obsolètes subsistent (PID 38884 et 14940) ; seul le PID 38360 sert le tunnel.
