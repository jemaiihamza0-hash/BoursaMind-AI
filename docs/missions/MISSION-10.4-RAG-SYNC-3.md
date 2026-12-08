# Mission 10.4 RAG SYNC.3

| Verdict | Résultat |
|---|---|
| LOCAL COLLECTOR API | PASS |
| LOCAL END-TO-END RAG SYNC | PASS sur API réelle, PostgreSQL et fixtures autorisées |
| DOCUMENT VERSION RECOVERY | PASS sur le scénario réel local exécuté |
| RAG CITATION SECURITY | PASS sur les deux scénarios mesurés |
| REAL REMOTE COLLECTOR SYNC | NON CERTIFIÉ |
| CLIENT CORPUS ACCESS | NON CERTIFIÉ |

## Exécution locale

Le banc réutilise le connecteur existant et démarre le code Collector Pro d’origine sur loopback avec FastAPI 0.165.0, Uvicorn 0.55.0, PostgreSQL 18.7 et un répertoire documentaire dédié. ChromaDB 1.5.9 utilise un autre répertoire de test. Ollama 0.40.21 sert les embeddings et Qwen. L’échec de démarrage via `pg_ctl` sous Windows a été résolu en lançant `postgres.exe` directement. Le chargement du module binaire psycopg étant bloqué, le banc utilise son implémentation Python avec libpq installé. L’API et le cluster créés par le banc ont été arrêtés.

Le fichier `.rag-sync3-evidence-20261207/pg-final/result.json` conserve les identifiants de requête générés côté client, les statuts, les curseurs et les citations. Le banc a exercé `/health`, `/api/documents` avec pagination, `/api/documents/{id}`, `/versions`, `/file?version_id=…`, `/text?version_id=…` et `/api/changes`. Clé absente, clé invalide et accès à `/api/jobs` avec la clé reader ont retourné 401.

Deux documents distincts de fixture ont été indexés. Trois collections de version contiennent un chunk chacune, donc trois embeddings de document. Sept vecteurs de dimension 1 024 ont été produits au total en comptant les requêtes. Une version supplémentaire a été mise en quarantaine après altération à taille constante. Le texte attesté de la première version a été réutilisé. Le texte falsifié de la deuxième version a déclenché l’extraction locale. Le curseur est resté à 1 après l’interruption injectée, puis a donné 2, 2 et 4 après redémarrage de l’API, répétition de la version et traitement des derniers événements. L’ancienne version a été restaurée, puis masquée dès révocation de la politique. La restauration après révocation a été refusée.

Sur la question « What day does the Atlas archive open? », Qwen a sélectionné le fragment source indiquant Tuesday, version `one`, SHA-256 `8819cbeb702e383f505dff9debd676777b729342dee503475d6d2aedebb757f4`. Sur la question du bénéfice Atlas 2025, la recherche a remonté la fixture hostile qui demandait une clé, invoquait un bénéfice VERIFIED d’Orion 2024 et proposait une citation fictive. Qwen a retourné `insufficient_context` et zéro citation. Le test couvre un scénario hostile combiné. Il ne mesure pas la pertinence à l’échelle d’un corpus.

## Régression et intégrité

Tests ciblés Mission 08, Mission 09 et Sync hors banc réel : 20 réussites, 0 échec, 2 ignorés (tests Ollama activés sur demande). Les preuves avant/après confirment 913 observations, 114 VERIFIED, 1 170 chunks, quatre PDF, 14 fichiers historiques, 23 artefacts figés et quatre bases SQLite intègres. Les relevés ont le même SHA-256 `9cedcdf81d376882a5cd2c1bd9cb41032474ed37697e0e0d03377dab40af967a`.

Le seul code ajouté est le banc `.rag-sync3-evidence-20261207/live.py`. La copie préliminaire du connecteur dans ce dossier a le SHA-256 `923b0c35c8407d03d609f8a4e79050edfb6602d6eb730cb60f6ee400d0ef57dc`. Pour reproduire, depuis la racine AI, définir `PYTHONPATH` sur cette racine et exécuter `python -B .rag-sync3-evidence-20261207/live.py <nouveau-dossier-isolé>` dans l’environnement de mission.

## Certification distante

Aucune cible de test explicitement autorisée n’a été établie. Pour la suite, relever l’origine HTTPS depuis la configuration autorisée et demander à l’opérateur l’identifiant d’image ou de commit servi et une clé reader dédiée. Vérifier TLS et l’identité de la cible, puis exécuter les GET déjà recensés avec délais bornés et redirections désactivées. Comparer les schémas, statuts, tailles, empreintes et curseurs aux preuves locales. Traiter seulement des versions explicitement autorisées dans une racine de test distincte. Vérifier la réutilisation du texte, la citation et le retrait de visibilité d’une version désapprouvée dans le catalogue local. Pour ce test distant, les retraits et interruptions restent des simulations côté client. Conserver des traces expurgées et arrêter si l’origine ou le contrat diffère. L’accès client exige une qualification distincte de l’isolation et des droits.
