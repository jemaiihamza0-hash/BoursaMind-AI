# Conformité — Groupe E : Administration (/admin/*)

Aucune maquette Figma pour l'administration : toutes les pages sont **dérivées de la charte** (mêmes tokens, même coque à sidebar flottante en dégradé navy→bleu, en-tête avec titre 30 px, cartes blanches 16 px, `KpiTile`, `CardHeader`, `.dtable`, `Tabs`, `Modal`, `Toggle`, pastilles de statut). Captures : `shots/final/E-<page>-desktop.png` (1440×1024, pleine page) et `E-<page>-mobile.png` (390×844, pleine page). Toutes les pages ont été chargées avec le compte admin de test, sans erreur console.

| Page | Route | Statut | Captures |
|---|---|---|---|
| Vue générale (KPI, santé plateforme via /admin/system-status, Collector Pro, activité) | /admin/overview | Conforme à la charte (pas de maquette) | final/E-vue-generale-{desktop,mobile}.png |
| Clients investisseurs | /admin/clients | Conforme à la charte | final/E-clients-* |
| Tous les comptes (filtre de rôle, GET /admin/users) + « Nouveau compte » (POST /admin/users) | /admin/clients?vue=comptes | Conforme à la charte ; flux de création testé (compte m05-test-intermediaire-*) | final/E-comptes-* |
| Demandes en cours | /admin/clients?vue=demandes | Conforme à la charte | final/E-demandes-* |
| Client 360 (accès, validation, Compte, Quota assistant, Intermédiaire, abonnement, historique) | /admin/clients/:id | Conforme à la charte ; PATCH compte, révocation sessions, quota, rattachement testés | final/E-client360-* |
| Compte sans dossier client (staff / intermédiaire, GET /admin/users/{id}) | /admin/clients/:id (404 client) | Conforme à la charte | final/E-compte-staff-* |
| Support — tickets (filtres, détail, statut/priorité/assignation, réponse, note interne) | /admin/support | Conforme à la charte ; flux testés sur un ticket m05-test | final/E-support-tickets-* |
| Support — messages de contact (statut, note) | /admin/support?vue=contact | Conforme à la charte ; flux testé | final/E-support-contact-* |
| Supervision (task-health, task-runs, métriques à la demande) | /admin/monitoring | Conforme à la charte ; /admin/metrics chargé seulement sur action et 404 affiché « non exposé au navigateur » | final/E-supervision-* |
| Sécurité (accès admins, échecs, journal d'audit paginé + détail) | /admin/security | Conforme à la charte | final/E-securite-* |
| Intégrations (Collector Pro, carte BoursaMind AI lecture seule, clôtures BVMT) | /admin/integrations | Conforme à la charte ; RAG retiré | final/E-integrations-* |
| Offres (tableau + éditeur en modale) | /admin/subscriptions | Conforme à la charte | final/E-offres-* |
| Site web (contenu, FAQ en modale) | /admin/site | Conforme à la charte | final/E-site-* |
| Paramètres (profil, mot de passe, réglages d'accès) | /admin/settings | Conforme à la charte | final/E-parametres-* |

Écarts restants : sur mobile, les tableaux larges (audit, clients, offres) défilent horizontalement au lieu de devenir des listes ; le quota assistant ne peut pas afficher la valeur actuelle avant enregistrement (pas d'endpoint de lecture).
