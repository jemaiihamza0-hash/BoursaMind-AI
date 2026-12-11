# Conformité — groupe D (Actualités, Mes notes, BoursaMind AI, Support, Paramètres & abonnement)

Captures finales dans `shots/final/` : 1440x1024 page entière (`-desktop`) et 390x844 (`-mobile`), compte investisseur premium, base de dev locale, backend :8000 (BoursaMind AI).

| Maquette | Route | Statut | Écarts restants | Capture |
|---|---|---|---|---|
| actualites-actualites.png | /app/news | conforme | Le 4e onglet « Publications » a été ajouté. Les icônes sont au trait (lucide), pas pleines | final/D-news-desktop.png, final/D-news-mobile.png |
| actualites-actualites-medias-sociaux.png | /app/news/social | écart | Aucune API de médias sociaux ni de sentiment : les KPI et les listes affichent un état « Non disponible », sans chiffres inventés | final/D-social-desktop.png, final/D-social-mobile.png |
| actualites-actualites-medias-sociaux-2.png | /app/news/social | écart | Même cause : le fil social n’est pas connecté | final/D-social-desktop.png |
| actualites-actualites-veille-juridique.png | /app/legal-watch | conforme | — | final/D-legal-watch-desktop.png, final/D-legal-watch-mobile.png |
| actualites-actualites-veille-juridique-2.png | /app/legal-watch (détail) | partiel | Le détail s’ouvre dans une modale et non dans une page dédiée | final/D-legal-watch-desktop.png |
| — (pas de maquette) | /app/publications | conforme à la charte | Nouvelle page : tableau des documents du marché | final/D-publications-desktop.png, final/D-publications-mobile.png |
| mes-notes-mes-notes.png | /app/notes | partiel | La barre d’outils est en markdown (gras, italique, barré, lien, image, listes) et n’a ni souligné ni couleur, faute d’éditeur WYSIWYG | final/D-notes-desktop.png, final/D-notes-mobile.png |
| mes-notes-chatbot-vide.png | /app/notes (panneau assistant) | conforme | — | final/D-notes-chatbot-empty-desktop.png |
| mes-notes-chatbot-conv.png | /app/notes (panneau assistant) | conforme | Échange réel avec BoursaMind AI, citations comprises | final/D-notes-chatbot-desktop.png, final/D-notes-chatbot-mobile.png |
| boursamind-ai-boursamind-ai.png | /app/ai (+ redirection depuis /app/assistant) | partiel | Pas de « Corbeille », faute d’API. Une ligne « Base documentaire » (tirée de /api/v1/ai/status) a été ajoutée | final/D-ai-desktop.png, final/D-ai-mobile.png |
| boursamind-ai-boursamind-ai-conver.png | /app/ai?c=… | partiel | Réponse réelle avec citations (PDF, page, extrait). Pas de pièce jointe dans le champ de saisie, faute d’API | final/D-ai-conversation-desktop.png |
| support-support.png | /app/support | conforme | Tableau sur desktop, cartes sur mobile | final/D-support-desktop.png, final/D-support-mobile.png |
| support-support-nouveau-ticket.png | /app/support (modale) | conforme | — | final/D-support-new-ticket-desktop.png |
| support-support-ticket-test.png | /app/support/:id | conforme | — | final/D-support-ticket-desktop.png, final/D-support-ticket-mobile.png |
| settings-et-abonnement-settings-1.png | /app/settings | partiel | Double authentification et déconnexion automatique marquées « non disponible », faute d’API. Icônes au trait | final/D-settings-desktop.png, final/D-settings-mobile.png |
| settings-et-abonnement-settings-nouveau-mot-de-passe.png | /app/settings (accordéon « Mot de passe ») | conforme | — | final/D-settings-password-desktop.png |
| settings-et-abonnement-settings-mot-de-passe-oublie.png | /app/settings (accordéon « Mot de passe oublié ? ») | conforme | — | final/D-settings-forgot-desktop.png |
| settings-et-abonnement-settings-mot-de-passe-oublie-2.png | /app/settings, /mot-de-passe-oublie | partiel | Dans les paramètres, le bouton est libellé « Fermer » et non « Retour à la connexion », parce que l’utilisateur y est connecté | final/D-settings-forgot-desktop.png |
| settings-et-abonnement-settings-mot-de-passe-oublie-3.png | /reinitialiser-mot-de-passe | conforme (non capturé) | Page atteinte par le lien reçu par e-mail : rendu du formulaire restylé seulement | — |
| settings-et-abonnement-settings-mot-de-passe-oublie-4.png | écran « Mot de passe modifié ! » | conforme (non capturé) | Fin du flux de réinitialisation par e-mail | — |
| — (pas de maquette) | /app/abonnement | conforme à la charte | Accessible depuis Paramètres. Les libellés de modules envoyés par le backend citent encore des modules supprimés | final/D-abonnement-desktop.png, final/D-abonnement-mobile.png |
| — (pas de maquette) | /app/profile | conforme à la charte | Questionnaire investisseur, lié depuis Paramètres. Un 404 apparaît dans la console tant que le profil n’existe pas | final/D-profile-desktop.png, final/D-profile-mobile.png |
| — (pas de maquette) | /app/professional | conforme à la charte | L’investisseur reçoit un 403, ce qui est attendu | final/D-professional-desktop.png |
