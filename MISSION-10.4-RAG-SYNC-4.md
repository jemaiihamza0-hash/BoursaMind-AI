# Mission 10.4 RAG SYNC.4

## Verdicts au 7 décembre 2026

| Contrôle | Verdict |
|---|---|
| DEPLOYED COLLECTOR API | NON CERTIFIÉ |
| REAL DOCUMENT EXPORT | NON CERTIFIÉ |
| REAL REMOTE RAG SYNC | NON CERTIFIÉ |
| DOCUMENT PROVENANCE | NON CERTIFIÉ |
| CLIENT CORPUS ACCESS | NON CERTIFIÉ |
| PRODUCTION RAG PUBLICATION NOT EXECUTED | Confirmé |

## Configuration auditée

Le runbook local BoursaMind `docs/operations/collector-integration.md` décrit Collector Pro sur OVH, avec liaison hôte `127.0.0.1:8000` et accès distant par tunnel SSH. Le port 18000 est un exemple côté poste. La révision `beef9c3e20de7846fe1483218b109b6d8235150a` est celle proposée dans les instructions. L’hôte effectif, la révision en exécution et la terminaison HTTPS restent à établir. La version déclarée par le code local est 1.0.0.

Le Compose local décrit PostgreSQL 17, les volumes `postgres` et `documents`, et les services `db`, `init-db`, `api`, `worker` et `extractor`. Le code distingue l’identité de lecture `X-API-Key` des opérations d’administration. Les routes documentaires exposent pagination, versions, original, texte et flux de changements avec curseur. La règle robots.txt est attachée aux jobs. L’état effectif des conteneurs, les journaux, les paramètres des jobs et les volumes distants restent non observés.

Le dépôt Collector Pro visible localement contient un fichier `.env.example`. Aucun `.env` Collector Pro ni variable d’environnement Collector n’a été observé dans la session. Aucun tunnel autorisé actif ni accès reader de test n’a pu être établi à partir des fichiers examinés. Aucun document distant n’a été désigné avec une autorisation d’indexation et d’usage RAG vérifiable.

## Mesures distantes

Aucune requête distante, aucun téléchargement et aucun import n’ont été exécutés. Les décomptes PDF, HTML, texte, JSON, tableaux, rapports financiers, BVMT et CMF sont **inconnus**. Il en va de même pour les décomptes collecté, extrait, filtré et à provenance vérifiée. Aucun document admissible n’a pu être confirmé pour cette mission. L’opération a produit zéro document synchronisé, zéro chunk et zéro embedding distant. Aucun checkpoint distant ni citation Qwen sur document réel n’a été enregistré. Les exercices de version, retrait, reprise et panne de SYNC.3 concernent le service local sur fixtures.

## Procédure de reprise

1. Confirmer avec l’opérateur l’hôte et l’origine effective, la révision de l’image ou le commit exécuté, la fenêtre de test, les limites de débit et le périmètre reader. Utiliser le tunnel autorisé si l’API écoute uniquement sur loopback. Pour une origine HTTPS, valider le certificat et garder les redirections désactivées. Injecter la clé de test par variable d’environnement ou gestionnaire de secrets.
2. Appeler en lecture seule `/health` et `/openapi.json` si exposé. Vérifier le refus sans clé sur `/api/documents`, puis tester la clé reader avec une petite page, des délais bornés et une seule requête à la fois. Comparer au contrat SYNC.3. Consigner les statuts et le schéma avec des identifiants de requête expurgés. Demander les métadonnées de déploiement et un extrait de journal expurgé à l’opérateur si ces informations sont hors du rôle reader.
3. Recenser les métadonnées dans le seul périmètre autorisé. Distinguer le format et la famille de source, le statut d’extraction, le résultat de filtrage et les droits. Publier des décomptes agrégés et signaler la couverture partielle.
4. Fixer un petit lot de documents et leurs versions. Vérifier, pour chacun, provenance, autorisation de conservation et de réutilisation pour le RAG, visibilité, taille et hash. Contrôler `/versions`, `/file?version_id=…` et, si attesté, le corps exact de `/text?version_id=…`. Exclure tout cas dont les droits ou l’intégrité restent indéterminés.
5. Dans une racine de test distincte, vérifier l’admission avec une politique bornée aux IDs et SHA-256 autorisés. Fixer une fenêtre de changements et un budget de requêtes avant exécution. La commande `sync` actuelle parcourt le flux jusqu’à épuisement et peut lire les métadonnées hors lot. Si le périmètre reader ou le débit impose une borne stricte, préparer d’abord un accès de test à flux borné ou une exécution avec limite explicite.
6. Vérifier les chunks et leurs citations, la dimension des embeddings, l’abstention Qwen, le checkpoint et l’absence de doublons au rejeu. Utiliser des événements déjà présents pour les versions distantes. Simuler les pannes et la révocation uniquement dans la copie locale. Contrôler l’absence de clés dans les preuves, puis comparer les empreintes historiques.
7. Une ouverture au gateway client nécessite une qualification distincte des droits de diffusion, du cloisonnement et de la révocation, ainsi que des tests d’autorisation et de non-divulgation. Les réponses documentaires restent distinctes des preuves financières VERIFIED.

## Intégrité

Les contrôles en lecture seule avant et après retrouvent 913 observations, dont 114 VERIFIED, 1 170 chunks, quatre PDF, 14 ressources historiques et 23 artefacts figés. Les quatre contrôles SQLite retournent `ok`. SHA-256 des relevés `9cedcdf81d376882a5cd2c1bd9cb41032474ed37697e0e0d03377dab40af967a`, identique à SYNC.3.

Les tests ciblés donnent 21 réussites et 1 test ignoré (certification financière Qwen de Mission 09, sur activation explicite). Le banc SYNC.3 a également été rejoué localement avec FastAPI, PostgreSQL 18.7, ChromaDB et Ollama réels. Deux fixtures, trois chunks, reprise `1 → 2 → 2 → 4`, citation attendue et abstention sur fixture hostile. Les processus API et PostgreSQL dédiés se sont arrêtés à la fin du banc. Les preuves locales figurent dans `.rag-sync4-local-replay-20261207/result.json`.
