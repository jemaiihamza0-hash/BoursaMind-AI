# SYNC.4 FIX — Accès OVH Collector Pro

## Reprise du 8 décembre 2026

Le propriétaire a autorisé explicitement le profil `boursamind-vps` en lecture seule et a confirmé l’empreinte ED25519 depuis la console OVH. La comparaison avec `known_hosts` a réussi. La connexion SSH à `57.129.153.191:22`, avec vérification stricte ED25519 et mode non interactif, a atteint l’authentification du compte `ubuntu` et a échoué avec `Permission denied (publickey,password)`. Aucune commande distante n’a été exécutée.

**OVH SERVER IDENTITY PASS.** Les verdicts DEPLOYED COLLECTOR API, READER AUTH, REAL DOCUMENT PROVENANCE et REAL REMOTE RAG SYNC restent NON CERTIFIÉS. La révision, les conteneurs, le port API, l’accès reader et le nombre de documents restent inconnus. Pour reprendre, fournir un profil SSH de diagnostic déjà fonctionnel dans cette session ou un tunnel approuvé vers le port Collector Pro. Pour les routes protégées, rendre disponible une clé reader par canal secret.

## Constat initial

Le profil SSH local `boursamind-vps` désigne `57.129.153.191:22`. Une clé ED25519 est enregistrée dans `known_hosts`, empreinte `SHA256:XGF7C3qd3IQf+8tNITtLjKrOZ2OnQy+MQ+WTLsK7t9k`. Il s’agit d’une référence locale. Le serveur n’a pas été contacté et l’empreinte n’a pas été confirmée par l’opérateur. Le contrôle automatique a rejeté la connexion SSH proposée car l’autorisation d’utiliser le profil sur cette cible précise n’était pas établie. La connexion n’a pas été exécutée.

Le runbook OVH indique `/opt/boursamind-collector`, le projet Compose `boursamind-collector` et l’API sur loopback, port 8000 par défaut ou un port adapté si celui-ci est occupé. Le SHA recommandé par le runbook est `beef9c3e20de7846fe1483218b109b6d8235150a`. Le HEAD du dépôt local est `cc3177a059fa672daee8f277d63a68c79d14ed47`. La révision active du conteneur demeure inconnue. Le Compose local prévoit PostgreSQL 17, les volumes `postgres` et `documents` et des services API, worker et extracteur. Nginx décrit les domaines BoursaMind et AI. Le proxy API vers le port 8000 ne démontre pas qu’il sert Collector Pro.

Le code local accepte `X-API-Key` pour le lecteur sur les routes documentaires. Aucune variable Collector n’a été observée dans l’environnement de session. La lecture locale a porté sur les directives d’hôte et les empreintes publiques SSH. Aucun secret n’a été affiché.

| Contrôle | Verdict |
|---|---|
| OVH SERVER IDENTITY | NON CERTIFIÉ |
| DEPLOYED COLLECTOR API | NON CERTIFIÉ |
| READER AUTH | NON CERTIFIÉ |
| REAL DOCUMENT PROVENANCE | NON CERTIFIÉ |
| REAL REMOTE RAG SYNC | NON CERTIFIÉ |

Routes distantes exercées : 0. Nombre de documents accessibles : inconnu. Documents autorisés confirmés, synchronisés, chunks et réponses Qwen : 0. Le vérificateur historique retrouve 913 observations, 114 VERIFIED, 1 170 chunks, quatre PDF, 23 artefacts figés et quatre bases SQLite intègres. Le relevé a la même empreinte que SYNC.4.

## Informations à obtenir

1. Confirmation explicite du propriétaire autorisant l’usage du profil `boursamind-vps` pour des contrôles de lecture sur cette adresse, ou fourniture d’un tunnel ou d’une origine HTTPS autorisée.
2. Empreinte de clé d’hôte obtenue d’une référence opérateur fiable et port interne Collector Pro actif. Pour HTTPS, origine attendue et périmètre de lecture.
3. Clé reader de test via un canal secret ou injectée dans `COLLECTOR_READER_API_KEY`.
4. Avant téléchargement et indexation, identifiants et versions du petit lot, provenance et preuve des droits de réutilisation RAG, visibilité autorisée et limites de débit.

Après ces confirmations, comparer la clé d’hôte avec vérification stricte, relever le service actif, sa révision et son port, puis tester le healthcheck et les GET documentaires avec la clé reader. Réserver tout téléchargement et toute synchronisation au lot approuvé.
