# Conformité de la refonte frontend M05 — 45 maquettes

Captures finales : `D:/BoursaMind-work/m05/shots/final/` (`<préfixe>-<page>-desktop.png` 1440×1024 pleine page, `-mobile.png` 390×844).
Détail par groupe : `conformity-A.md` … `conformity-F.md` dans ce dossier (A Marché/Surveillance/Watchlist, B Analyses/Scénarios, C Portefeuille/Trading, D Actualités/Notes/AI/Support/Paramètres, E Administration, F public/auth/statuts).

**Bilan : 31 conformes, 12 partiels, 2 écarts (aucune API).**

Écarts transverses (toutes pages) : logos de sociétés remplacés par des monogrammes (aucune source de logos) ; icônes au trait (lucide) au lieu des icônes pleines des maquettes.

| # | Maquette | Route | Statut | Écarts restants | Capture |
|---|---|---|---|---|---|
| 1 | boursamind-dashboard | /app | partiel | « Contexte international » en état « non connecté » (aucune donnée) ; filtres d'actualités = catégories du flux (Marché/Sociétés/Officielles) au lieu de Résultats/Dividendes/Communiqués | dashboard-* |
| 2 | marche-boursamind | /app/market | conforme | Carte du marché limitée aux 30 valeurs les plus échangées ; cotations via /market/quotes groupé | A-market-* |
| 3 | surveillance-evenements-detectes | /app/surveillance | conforme | — | A-surveillance-* |
| 4 | surveillance-alertes | /app/alerts | conforme | Une condition par alerte (pas d'alertes multi-conditions côté API) | A-alerts-* |
| 5 | surveillance-notifications | /app/notifications | conforme | Corbeille branchée (DELETE) ; masquée pour les diffusions plateforme (404) | A-notifications-* |
| 6 | watchlist | /app/watchlist | conforme | — | A-watchlist-* |
| 7 | analyses-analyse-1-new-user | /app/analysis | conforme | — | B-analysis-home-* |
| 8 | analyses-analyse-1-exisiting-user | /app/analysis | conforme | Colonne « Variation quotidienne » abrégée | B-analysis-home-* |
| 9 | analyses-analyse-vue-d-ensemble | /app/analysis/:t | partiel | Score « —/100 » quand le backend ne fournit pas de score ; mini-graphique sans réticule | B-overview-* |
| 10 | analyses-analyse-graphique | /app/analysis/:t?tab=chart | partiel | Barre d'outils complète du moteur conservée (plus dense) ; historique sans capitaux/transactions (non fournis) | B-chart-* |
| 11 | analyses-analyse-details | modale Détails | conforme | — | B-details-* |
| 12 | analyses-analyse-comparer | ?tab=compare | conforme | Métriques limitées à /api/v1/ai/compare | B-compare-* |
| 13 | analyses-analyse-ajouter-une-position | modale | conforme | — | B-add-position-* |
| 14 | analyses-analyse-stimuler-une-position | modale (clôture) | conforme | — | B-simulate-* |
| 15 | analyses-analyse-stimuler-une-position-2 | modale (limite) | conforme | — | B-simulate-limit-* |
| 16 | scenarios-scenarios | /app/scenarios | partiel | /scenarios/run renvoie N/D pour résultat net, BPA, ROE… : lignes listées comme indisponibles | B-scenarios-* |
| 17 | scenarios-scenarios-vide | /app/scenarios | conforme | — | B-scenarios-empty-* |
| 18 | portefeuille-vue-d-ensemble | /app/portfolio | partiel | Historique des liquidités = versements/retraits seulement (suivi manuel) ; comparaison TUNINDEX calculée sur les périodes de détention | C-portefeuille-vue-ensemble-* |
| 19 | portefeuille-positions-ouvertes | ?tab=open | conforme | — | C-portefeuille-positions-ouvertes-* |
| 20 | portefeuille-positions-ouvertes-historique-liquidite | ?tab=open | partiel | Même écart que #18 | C-portefeuille-positions-ouvertes-* |
| 21 | portefeuille-position-cloturee | ?tab=closed | conforme | — | C-portefeuille-positions-cloturees-* |
| 22 | portefeuille-historique | ?tab=history | conforme | — | C-portefeuille-historique-* |
| 23 | portefeuille-historique-vide | ?tab=history | conforme | Non capturé (compte de test avec historique) | — |
| 24 | portefeuille-gerer-mes-liquidites | modale | conforme | — | C-portefeuille-liquidites-modal-* |
| 25 | trading-virtuel-1 | /app/paper-trading | conforme | /app/simulator redirige ici | C-trading-* |
| 26 | trading-virtuel-2 | onglet Ordres & exécutions | conforme | Capture vide : pas de séance EOD exploitable sur le backend local | C-trading-* |
| 27 | actualites-actualites | /app/news | conforme | Onglet « Publications » ajouté | D-news-* |
| 28 | actualites-medias-sociaux | /app/news/social | écart | Aucune API de médias sociaux : état « non disponible » | D-social-* |
| 29 | actualites-medias-sociaux-2 | /app/news/social | écart | Idem | D-social-* |
| 30 | actualites-veille-juridique | /app/legal-watch | conforme | — | D-legal-watch-* |
| 31 | actualites-veille-juridique-2 | /app/legal-watch (détail) | partiel | Détail en modale au lieu d'une page | D-legal-watch-* |
| 32 | mes-notes-mes-notes | /app/notes | partiel | Éditeur markdown (pas de souligné/couleur) | D-notes-* |
| 33 | mes-notes-chatbot-vide | /app/notes (panneau) | conforme | — | D-notes-chatbot-empty-* |
| 34 | mes-notes-chatbot-conv | /app/notes (panneau) | conforme | Réponses réelles avec citations | D-notes-chatbot-* |
| 35 | boursamind-ai | /app/ai | partiel | Pas de corbeille de conversations (aucune API) | D-ai-* |
| 36 | boursamind-ai-conver | /app/ai?c= | partiel | Pas de pièce jointe (aucune API) | D-ai-conversation-* |
| 37 | support-support | /app/support | conforme | — | D-support-* |
| 38 | support-nouveau-ticket | modale | conforme | — | D-support-new-ticket-* |
| 39 | support-ticket-test | /app/support/:id | conforme | — | D-support-ticket-* |
| 40 | settings-1 | /app/settings | partiel | Double authentification et déconnexion automatique « non disponibles » (aucune API) | D-settings-* |
| 41 | settings-nouveau-mot-de-passe | /app/settings | conforme | — | D-settings-password-* |
| 42 | settings-mot-de-passe-oublie | /app/settings | conforme | — | D-settings-forgot-* |
| 43 | settings-mot-de-passe-oublie-2 | /mot-de-passe-oublie | partiel | Bouton « Fermer » dans les paramètres (utilisateur connecté) | D-settings-forgot-* |
| 44 | settings-mot-de-passe-oublie-3 | /reinitialiser-mot-de-passe | conforme | Non capturé (lien reçu par e-mail) | — |
| 45 | settings-mot-de-passe-oublie-4 | « Mot de passe modifié ! » | conforme | Non capturé (fin du flux e-mail) | — |

Pages sans maquette (dérivées de la charte) : Marché › indices, OPCVM, calendrier (A) ; fondamentaux, analyse technique, décision, stratégies, guide, glossaire (B) ; score investisseur, journal, rapports, rapport partagé (C) ; publications, abonnement, profil, espace professionnel (D) ; administration ×14 dont Sécurité, Support, Supervision (E) ; site public ×13, authentification, statuts, 404 (F).
