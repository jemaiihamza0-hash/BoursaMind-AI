# Mission 10.4 RAG Sync

Le parcours opérateur relie le flux Collector Pro au catalogue d’ingestion SQLite de Mission 08, à des collections ChromaDB dédiées et à la recherche documentaire avec Ollama. La preuve de préservation historique confirme 913 observations, 114 VERIFIED, 1 170 chunks, 14 fichiers historiques dont les quatre PDF et 23 artefacts de release figée. Les quatre contrôles SQLite retournent `ok`. Le relevé courant concorde avec la référence certifiée, SHA-256 `9cedcdf81d376882a5cd2c1bd9cb41032474ed37697e0e0d03377dab40af967a`.

## Exploitation locale

Depuis la racine BoursaMind AI, utiliser `python -m app.ingestion.collector_sync sync --collector <origine> --root <dossier-dédié> --config config/collector_sync.json`. Fournir la clé reader par `COLLECTOR_READER_API_KEY`. Les opérations `reconcile`, `search --question "…"` et `answer --question "…"` utilisent les mêmes chemins. Sous Windows, le pipeline détecte également le dossier `tessdata` de l’installation Tesseract.

La configuration déclare Collector Pro comme fournisseur central approuvé par l’opérateur et limite uniquement le périmètre technique : formats, taille maximale, domaines ou identifiants de sources optionnels et statuts d’extraction exclus. Les contrôles de SHA-256, taille, version, identité, extraction, provenance et qualité restent appliqués. Il n’existe plus de validation juridique document par document dans BoursaMind AI.

## Contrats et reprise

- `GET /api/changes?cursor=&limit=` fournit les documents à recontrôler par ordre de curseur. La première exécution part de zéro et traite la version courante annoncée par `GET /api/documents/{id}`.
- `GET /api/documents/{id}/file?version_id=…` sert les octets de la version. La taille et le SHA-256 sont contrôlés avant extraction. Le texte Collector Pro `/text` et l’historique `/versions` ont été audités. Le parcours livré extrait depuis l’original et conserve le statut Collector dans ses métadonnées.
- Chaque version possède une collection distincte. Les identifiants de chunks combinent une position déterministe et un SHA-256 du texte. Ollama utilise `qwen3-embedding:0.6b` et valide la dimension 1 024. Une reprise réutilise les identifiants déjà présents.
- La transaction SQLite publie la référence à la collection complète ou enregistre le statut récupérable avant de valider le curseur. Une erreur de transport ou d’embedding interrompt le lot. `reconcile` retente les documents suivis et masque les originaux disparus, retirés ou hors périmètre technique. Collector Pro ne fournit pas de notification de suppression chez le fournisseur. Les anciennes collections restent sur disque pour inspection ou restauration manuelle avec revalidation d’intégrité.
- La taille maximale est de 20 Mio. Le PDF natif ou OCR conserve ses pages, le HTML est nettoyé, JSON et CSV conservent leur structure sous forme textuelle. Les tableaux PDF restent limités au texte extrait par Mission 08. Les dates de publication absentes restent inconnues.
- La recherche retourne les passages et les références source/version/hash. Qwen sélectionne des citations parmi les passages retrouvés. Le code retourne uniquement les passages référencés par des indices valides et s’abstient en l’absence de citation. Les passages sont du contexte documentaire. Aucun chemin d’écriture vers les observations financières n’est utilisé.

## Fichiers et preuves

- `app/ingestion/collector_sync.py` contient le parcours opérateur.
- `app/ingestion/chroma_ingest.py` mutualise l’embedding avec Mission 08. La copie préalable se trouve dans `.rag-sync-backup-20261207-190528`, SHA-256 `79f31b36ff6a0536f9f8149cac1f2b3dcd8b4504244500c73b27e4101cbb8e31`.
- `tests/test_collector_sync.py` couvre le parcours sur une API de fixture et ChromaDB isolée. Un essai sur loopback a vérifié les vecteurs Ollama réels et la sélection de citation par Qwen.
- `.rag-sync-integrity-20261207.json` contient les empreintes et les comptages historiques.

Les tests ciblés Mission 08 et 09 ont donné 15 réussites et 1 test ignoré après configuration du répertoire Tesseract. La suite sync avec Ollama a donné 3 réussites. Le test de synchronisation enrichi du cas SHA-256 invalide a ensuite donné 2 réussites avec l’essai Ollama désactivé.

La certification est locale et partielle. Le flux Collector Pro utilisé pour les tests est simulé. Aucun export documentaire réel autorisé ni cible distante autorisée n’a été fourni. La certification distante et le parcours réel restent ouverts. La protection contre l’injection documentaire n’a pas fait l’objet d’une qualification adversariale complète. La restauration opérateur et la comparaison à grande échelle des collections restent à qualifier.
