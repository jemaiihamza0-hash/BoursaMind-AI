# SYNC.4 — Reprise d’intégration Collector Pro — PARTIAL

Date : 8 décembre 2026 (Africa/Tunis).

## Verdict

**PARTIAL**. L’import réel a démarré et cinq documents Collector sont publiés dans SQLite et ChromaDB avec 64 chunks/embeddings. Qwen a retrouvé et cité des informations Collector réelles sur Attijari Leasing et BEST LEASE. Le tunnel SSH s’est ensuite interrompu pendant le deuxième lot. Le checkpoint durable est resté à 5/2 440, les vecteurs de staging sont conservés, et un processus `watch` actif réessaie automatiquement toutes les 60 secondes. L’import complet, l’extraction financière structurée et la comparaison bancaire restent bloqués tant que le tunnel n’est pas réauthentifié.

## État de la source

- Documents inventoriés : 2 440/2 440.
- Curseur local et distant vérifié : 42 973.
- Clé Reader : présente dans le processus, valeur jamais affichée.
- Authentification `X-API-Key` : réussie avant l’import.
- Documents techniquement admissibles : 2 378.
- Contenus uniques admissibles : 2 234.
- Copies SHA-256 exactes : 144.
- Documents isolés techniquement : 62.

Motifs d’isolation, avec chevauchements possibles :

- 46 XLSX non pris en charge ;
- 15 extractions `failed`, `empty` ou `unsupported` ;
- 6 fichiers supérieurs à 20 Mio.

Les formats non pris en charge sont isolés sans bloquer le reste du flux.

## Import réel

- Documents publiés : 5.
- Versions publiées : 5.
- Collections ChromaDB publiées : 5.
- Nouveaux chunks publiés : 64.
- Nouveaux embeddings publiés : 64.
- Collections présentes, staging inclus : 13.
- Vecteurs présents, staging inclus : 368.
- Vecteurs de staging non encore publiés : 304 ; ils seront réutilisés à la reprise.
- Nouvelles observations financières structurées : 0.

Documents publiés :

1. `cap_oblig_sicav_ef30092026.pdf` ;
2. émission « Attijari Leasing Subordonné 2025-1 » ;
3. page société BEST LEASE ;
4. page CMF « Valeurs mobilières » ;
5. page CMF « Bulletins officiels ».

Chaque publication conserve l’URL originale, la version Collector, le SHA-256 du document, la méthode d’extraction et le SHA-256 du chunk.

## Reprise par lots

`reconcile` fonctionne désormais par lots transactionnels et persistants :

- taille utilisée : 5 documents ;
- checkpoint courant : 5/2 440 ;
- signature : configuration + état d’inventaire + curseur incrémental ;
- reprise : au premier document du lot non commité ;
- collections partielles : réutilisation des identifiants de chunks déjà écrits ;
- second passage après achèvement : retour immédiat sans retraitement ;
- option `--force` disponible pour une revalidation explicite.

Une coupure réelle a été observée pendant le deuxième lot avec `WinError 10061`. Les cinq premières publications sont restées intactes et le lot interrompu n’a pas été publié partiellement dans SQLite.

## Extraction et embeddings

Le connecteur vérifie toujours le fichier original par taille et SHA-256. Lorsque Collector annonce `extraction_status=done`, le texte Collector est accepté après contrôle de l’identité du document, de la version, du statut, de la structure des pages et de la cohérence du texte. Cela évite un OCR local redondant.

Les embeddings utilisent Ollama et `qwen3-embedding:0.6b`, dimension 1 024, sans API payante. Les requêtes d’embedding sont regroupées jusqu’à 256 textes. Les collections sont dédupliquées par SHA-256 du contenu ; les provenances documentaires restent distinctes.

## Test Qwen réel

Question exécutée :

> Quels éléments documentaires concernent l’emprunt subordonné Attijari Leasing 2025-1 et quelles informations sont disponibles sur BEST LEASE ?

Résultat : `documentary_context` avec deux citations réelles :

- page CMF de l’émission Attijari Leasing, version `69b1c25d-287d-4a7b-b7e2-d9e5432939df`, SHA-256 `03f459610107888654061790c5c6ac9c6efe55e89b70e67055169e2c1ae1ec32` ;
- page Bourse de Tunis BEST LEASE, version `5416d42c-65b5-47d9-ac56-f66f9f37ca1f`, SHA-256 `626404cd6a4f9baa952effd60bdb5a4d6f864bf35df7d8b752e9614902f65d8e`.

Le second passage cité mentionne notamment les publications BEST LEASE au 30/09/2026 et les états financiers semestriels au 30/06/2026. Qwen n’a retourné que des indices de citations valides ; les URL, versions et empreintes proviennent du catalogue.

## Intelligence financière

Les cinq documents actuellement publiés ne constituent pas encore un ensemble suffisant pour :

- comparer plusieurs banques tunisiennes avec des périodes et périmètres homogènes ;
- calculer des ratios bancaires vérifiés ;
- analyser intégralement un rapport annuel ;
- créer des observations financières structurées avec contrôles de chiffres, unités et périodes.

Des documents cibles ont été identifiés dans l’inventaire, notamment les états financiers BIAT, Attijari Bank, UBCI, STB et UIB. Une commande de réconciliation ciblée par `--document` a été ajoutée pour les intégrer en priorité dès le retour du tunnel, sans attendre la fin des 2 440 entrées.

## Synchronisation automatique

`watch` exécute maintenant, dans cet ordre :

1. reprise du `reconcile` par lots ;
2. synchronisation incrémentale depuis le curseur ;
3. publication du monitoring ;
4. nouvelle tentative après erreur réseau.

Processus actif au moment du rapport :

- PID : 30780 ;
- intervalle : 60 secondes ;
- batch : 5 ;
- stdout : `.sync4-final-20261208/watch.stdout.log` ;
- stderr : `.sync4-final-20261208/watch.stderr.log`.

État monitoré : 5 publiés, 2 435 encore marqués hors publication, offset 5/2 440, `completed=false`.

## Tests

- Suite complète finale : 155 réussis, 3 ignorés, 2 sous-tests réussis.
- Tests ciblés du checkpoint par lots : 6 réussis, 1 ignoré.
- Qwen réel sur documents Collector : réussi avec deux citations vérifiables.
- Un avertissement de dépréciation OpenTelemetry/FastAPI reste non bloquant.

## Intégrité historique

- Observations historiques : 913.
- Observations VERIFIED : 114.
- Chunks historiques : 1 170.
- Empreintes historiques : 14/14 inchangées lors du dernier contrôle complet.
- Les bases historiques et le catalogue SYNC.4 ont retourné `PRAGMA integrity_check = ok`.

## Blocage restant

Le port `127.0.0.1:18481` n’écoute plus. Une fenêtre SSH interactive a été ouverte ; elle nécessite l’authentification de l’opérateur :

```powershell
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:18481:127.0.0.1:18481 ubuntu@57.129.153.191
```

Dès que le tunnel revient, le processus `watch` reprend automatiquement à l’offset 5. Aucune modification de Collector Pro, aucun push, aucun secret exposé et aucun service AI payant n’ont été utilisés.

## Addendum final — récupération, diagnostic et performance (8 décembre 2026)

### Verdict actualisé

**PARTIAL**. La panne de progression a été identifiée et corrigée, le tunnel est de nouveau opérationnel et l’import a repris avec plusieurs commits consécutifs. Le traitement complet des 2 440 documents n’est toutefois pas terminé et Ollama n’utilise pas encore le GPU disponible ; un verdict `PASS` serait donc prématuré.

### Cause racine établie

- L’ancien worker n’était pas en deadlock : après un échec rapide il dormait dans la boucle `watch`.
- Le lot d’embeddings avait été porté à 256 textes. Ollama s’exécute réellement sur CPU (`size_vram=0`) malgré la RTX 5050 Laptop ; une requête réelle de 224 chunks manquants a dépassé le timeout HTTP borné de 180 secondes et levé `httpx.ReadTimeout`.
- La boucle `watch` absorbait cette exception sans journal structuré. Le lot SQLite étant atomique, aucun checkpoint n’était avancé, donnant l’impression d’un gel à 5/2 440.
- Les 304 vecteurs déjà présents en staging n’étaient pas perdus : les identifiants de chunks adressés par contenu permettent leur réutilisation sans nouvel embedding.

### Corrections appliquées

- sous-lots Ollama ramenés de 256 à 32, taille mesurée compatible avec le timeout CPU ;
- télémétrie structurée et persistante dans `.sync4-final-20261208/sync_progress.json` : document, phase, compteurs, erreurs et retries ;
- journalisation de `watch_error` et persistance du type d’erreur dans `collector_sync_status.last_error` ;
- conservation de la transaction atomique par lot de cinq documents et du checkpoint persistant ;
- réutilisation des collections Chroma partielles avant tout appel Ollama ;
- arrêt propre de l’ancien worker uniquement après confirmation de son inactivité, puis démarrage d’un seul watch instrumenté.

Fichier de code modifié : `app/ingestion/collector_sync.py`. Aucun fichier Collector Pro, aucune donnée historique et aucun secret n’ont été modifiés.

### Validation réelle de la reprise

- tunnel Collector : `GET /health` = HTTP 200 ;
- watch final : PID parent 23536, worker PID 10124 ; aucun deuxième worker Collector lancé ;
- commits observés successivement : offsets 10, 15, 20, 25 puis 30 ;
- checkpoint durable au relevé : 30/2 440, `completed=false`, curseur 42 973 ;
- entrées traitées au checkpoint : 30 ; 29 publiées, 1 isolée avec `quarantined:extraction_failed` ;
- documents encore à parcourir : 2 410 dans l’inventaire complet ;
- collections Chroma : 35 ; vecteurs totaux : 1 045 ;
- vecteurs rattachés aux 29 publications : 580 ; vecteurs en staging réutilisable : 465 ;
- document actif au relevé : `0442c1ce-b733-4adb-926a-8a514511533e`, PDF de 15 940 678 octets, 103 pages et 274 chunks, en embedding ;
- erreurs/retries du watch final au relevé : 0/0 ; `last_error=null` ;
- SQLite SYNC.4 : `PRAGMA integrity_check = ok`.

### Mesures de performance

- avant correction : 0 document commité/minute pendant la fenêtre observée de 73 secondes ; requête de 224 embeddings en échec après 180 secondes ;
- benchmark Ollama, lot de 32 textes : 31,7 secondes, environ 1,01 texte/seconde, dimension 1 024 ;
- chunks financiers longs réels : environ 0,49 à 0,86 chunk/seconde selon la longueur ;
- PDF de 147 chunks : extraction puis cinq sous-lots terminés sans timeout ;
- reprise globale observée de l’offset 5 à l’offset 30 : 25 documents traités et cinq checkpoints atomiques consécutifs ; la cadence documentaire varie fortement avec les PDF (taille, pages et nombre de chunks) et ne doit pas être extrapolée à partir des seules pages HTML courtes.

L’optimisation est adaptée au runtime réellement disponible, pas seulement au matériel déclaré. Le blocage de performance restant est externe au pipeline : le runtime Ollama détecte actuellement `total_vram=0 B` et charge le modèle sur CPU. L’installation/service Ollama est hors du workspace et n’a pas été modifié pendant cette mission.

### Tests et intégrité

- connecteur ciblé : 6 réussis, 1 ignoré ;
- suite active complète : 155 réussis, 3 ignorés, 2 sous-tests réussis en 121,79 secondes ;
- avertissements non bloquants : dépréciation OpenTelemetry et cache pytest non accessible ;
- observations historiques : 913, dont 114 VERIFIED ;
- chunks historiques : 1 170 ;
- empreintes historiques : 14/14 conservées selon le manifeste d’intégrité ;
- aucun effacement, aucune migration destructive, aucun push et aucun déploiement.

### Blocages restants

- l’import intégral continue en arrière-plan et n’est pas achevé ;
- Ollama ne bénéficie pas de la RTX 5050 dans son runtime actuel ;
- les validations Qwen multi-banques, rapport annuel complet et nouvelles observations structurées devront être rejouées après l’arrivée d’un corpus bancaire suffisant au checkpoint publié.

Le watch final reste actif avec les journaux `.sync4-final-20261208/watch.final.stdout.log` et `.sync4-final-20261208/watch.final.stderr.log`. Il doit être laissé en fonctionnement pour terminer l’import.
