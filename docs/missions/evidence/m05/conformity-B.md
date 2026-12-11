# Conformité — groupe B (Analyses, Scénarios, pages hors navigation)

Captures : `D:/BoursaMind-work/m05/shots/final/B-<page>-desktop.png` (1440x1024, page entière) et `B-<page>-mobile.png` (390x844). Les modales sont capturées dans le viewport, sans page entière.

| Maquette | Route | Statut | Écarts restants | Capture |
|---|---|---|---|---|
| analyses-analyse-1-new-user | /app/analysis (sans recherche récente) | conforme | Logos remplacés par des monogrammes (aucune API de logos) | B-analysis-home-* |
| analyses-analyse-1-exisiting-user | /app/analysis (puces de recherches récentes, watchlist) | conforme | Monogrammes ; colonne « Variation quotidienne » abrégée en « Variation » pour que le tableau tienne | B-analysis-home-* |
| analyses-vue-d-ensemble | /app/analysis/:ticker | partiel | Score global « —/100 » quand le backend renvoie overall_score = null ; mini-graphique sans infobulle à réticule ; libellé des onglets selon le moteur (Décision à la place de SWOT) | B-overview-* |
| analyses-graphique | /app/analysis/:ticker?tab=chart | partiel | Barre d'outils complète du moteur conservée (indicateurs, motifs, S/R, comparer, tracés, objets, exports), donc plus dense que la maquette ; Historique sans colonnes Capitaux/Transactions (non fournies par l'API) | B-chart-* |
| analyses-details (modale) | ?tab=chart → Détails | conforme | — | B-details-* |
| analyses-comparer | ?tab=compare&with=… | conforme | Matrice financière limitée aux métriques renvoyées par /api/v1/ai/compare | B-compare-* |
| analyses-ajouter-une-position (modale) | ?tab=chart → Ajouter une position existante | conforme | — | B-add-position-* |
| analyses-stimuler-une-position (clôture) | ?tab=chart → Simuler une position | conforme | — | B-simulate-* |
| analyses-stimuler-une-position (limite) | idem → Ordre à cours limité | conforme | — | B-simulate-limit-* |
| (sans maquette) Fondamentaux | ?tab=fundamental | dérivé | Données /api/v1/ai/companies/{t}/financials|history avec statut et lien vers la source et la page | B-fundamental-* |
| (sans maquette) Analyse technique / Décision | ?tab=technical, ?tab=decision | dérivé | Décision = journal uniquement | B-technical-*, B-decision-* |
| scenarios-scenarios | /app/scenarios (après « Lancer le stress test ») | partiel | Le moteur renvoie N/D pour le résultat net, le BPA, le ROE… de BIAT (fondamentaux absents côté /scenarios) : ces lignes sont listées comme indisponibles au lieu d'être montrées comme dans la maquette ; jauge à 0 % | B-scenarios-* |
| scenarios-scenarios-vide | /app/scenarios | conforme | — | B-scenarios-empty-* |
| (sans maquette) Stratégies / Guide / Glossaire | /app/analysis/:t/strategies, /app/analysis/:t/guide, /app/glossaire | dérivé | Habillage aux jetons de la charte, moteur inchangé | B-strategies-*, B-guide-*, B-glossary-* |
