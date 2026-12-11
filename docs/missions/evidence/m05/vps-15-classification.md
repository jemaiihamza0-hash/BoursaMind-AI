| # | Fichier VPS (backend/app) | Nature de l'écart vs release 2014fcf | Décision M05 |
|---|---|---|---|
| 1 | config.py | `nvidia_build_api_key` | Obsolète (moteur NVIDIA supprimé, §5) |
| 2 | schemas/ai_settings.py | schémas du banc de test NVIDIA | Obsolète |
| 3 | api/routes/admin_console.py | routes `/admin/ai/test/nvidia` | Obsolète ; l'admin lit l'état de BoursaMind AI |
| 4 | services/chat_service.py | mode de réponse OpenAI/NVIDIA | Obsolète ; IA via BoursaMind AI |
| 5 | services/site_settings_service.py | réglage `rag_response_mode` | Obsolète |
| 6 | services/rag_response_generation.py (ajouté hors Git) | génération NVIDIA | Obsolète, non porté |
| 7 | BoursaMind-RAG/app/financial/orchestrator.py (ancien RAG, 103 lignes modifiées) | orchestration des réponses RAG | Obsolète : service BoursaMind-RAG retiré de l’architecture |
| 8 | services/fundamentals_service.py | rendement du dividende limité aux exercices récents | Déjà intégré en local (version plus stricte : date de séance) |
| 9 | services/scoring_service.py | confiance des chiffres officiels exposée | Porté en M05 (e1f33c9) |
| 10 | api/routes/charts.py | paramètre `frequency` | Déjà intégré |
| 11 | schemas/chart.py | fréquences, source, montant, transactions | Fréquences déjà présentes ; provenance portée en M05 (e1f33c9) |
| 12 | services/chart_service.py | agrégation source/montant/transactions | Porté en M05 (e1f33c9), agrégation plus stricte |
| 13 | services/indicators.py | annualisation `periods_per_year` | Déjà intégré |
| 14 | domains/bvmt/parsers/financials.py | alias de trésorerie | Sans objet : extraction documentaire déléguée à BoursaMind AI |
| 15 | domains/bvmt/parsers/bulletin.py | lecture positionnelle des cours d'actions dans le PDF | Non porté : Platform ne lit plus que les indices du bulletin fourni par Collector Pro ; les cours viennent de Collector Pro |
