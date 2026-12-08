# Mission 10.4 RAG SYNC.2

## Changements et sauvegarde

`app/ingestion/collector_sync.py` ajoute la réutilisation du texte, l’historique des publications, la restauration et la validation stricte de la sortie Qwen. `tests/test_collector_sync.py` couvre ces transitions et des sorties hostiles. Les copies avant modification figurent dans `.rag-sync2-backup-20261207-191240`.

| Copie | SHA-256 |
|---|---|
| collector_sync.py | e918e7edb35e29d3dd0cea19f37f926b788b1c91c25264315b94acf522a940ba |
| test_collector_sync.py | 1b287d2534b251e6722d04a264136f5cea32139187caad0d39eac082b32cf6c6 |

## Texte et versions

Le lecteur vérifie l’original téléchargé via `/file?version_id=…`. La réutilisation exige le SHA-256 exact du corps JSON de `/text?version_id=…` dans la politique opérateur sous `extracted_text_sha256`. Les deux identifiants, l’état `done`, le texte agrégé et les pages sont contrôlés. Pour un PDF, la numérotation doit correspondre au nombre de pages de l’original. Une divergence ou l’absence d’empreinte déclenche l’extraction locale Mission 08. Chaque chunk distingue les méthodes.

`restore --document <id> --version <version>` reprend les options de `sync` et exige un document suivi actuellement publié, une origine cohérente, une ancienne version connue et une politique autorisant explicitement son SHA-256. L’original historique est recontrôlé. La restauration reste en place lors de la réconciliation avec la même version amont. En cas de nouvelle version amont, la politique courante est réévaluée. Une entrée `withdrawn: true` bloque l’exposition et la restauration. Les collections restent disponibles sur disque. Le curseur et la publication restent transactionnels dans le catalogue. Une erreur réseau, ChromaDB ou Ollama laisse le lot à rejouer.

## Sécurité et réparation

Qwen reçoit les passages comme données utilisateur et renvoie seulement des indices de citation exploitables. L’application ignore les champs supplémentaires, les indices invalides et les références inventées. Les passages cités restent du texte documentaire non vérifié. Evidence Guard reste sur le parcours financier existant et ses tests ciblés figurent dans la régression. La recherche documentaire n’accède ni aux mécanismes d’admission financière ni à des outils d’exécution. Les essais adversariaux utilisent des sorties simulées et couvrent le bornage des citations et des actions. Ils ne prouvent pas que Qwen sélectionne toujours le bon passage pour une société, une année ou un périmètre comptable.

Après une interruption, relancer `sync` avec le même catalogue et les mêmes collections. Utiliser `reconcile` pour les versions suivies et les retraits. Si une collection manque ou si son contenu est incohérent, préserver le dossier comme preuve et reconstruire dans un nouveau dossier isolé à partir du flux autorisé. Vérifier les documents, hashes et citations avant de sélectionner le nouveau dossier. La reconstruction ne restaure pas les choix manuels sans revalidation de l’opérateur. Le retrait par disparition amont est détecté à la réconciliation. L’approbation courante permet un masquage immédiat à la lecture.

## Intégrité et portée

Les instantanés `before.json` et `after.json` sont identiques. Ils couvrent 913 observations, 114 VERIFIED, 1 170 chunks, quatre PDF, 14 fichiers historiques, 23 artefacts figés et quatre contrôles SQLite réussis. SHA-256 du relevé `9cedcdf81d376882a5cd2c1bd9cb41032474ed37697e0e0d03377dab40af967a`.

La synchronisation de fixture utilise un transport simulant les contrats Collector Pro. ChromaDB est réelle et isolée. L’essai séparé d’embedding et de citation utilise Ollama et Qwen sur loopback. La certification complète exige encore une exécution continue contre l’API Collector Pro réelle sur fixtures, puis une cible distante explicitement autorisée avec une clé reader et des documents dont les droits sont attestés. Les essais disque, panne ChromaDB, concurrence multi-processus et adversarial Qwen sur corpus financier restent ouverts. Le gateway client reste hors du parcours.

La régression ciblée Mission 08, 09, 10.4 et RAG Sync donne **66 réussites, 0 échec et 1 test ignoré**. Le test ignoré est la certification financière Qwen de Mission 09, conditionnée par `BOURSAMIND_CERTIFY_QWEN=1`. Le test Qwen documentaire est inclus dans les réussites.
