"""Evidence-bound editorial explanation of a verified research artifact."""
import json

import httpx

from . import ollama_client
from .financial_reporting import EditorialChoice, approved_order
from .ml_registry import read_artifact


async def explain_evaluation(registry, identifier, *, french=False):
    try:
        artifact = read_artifact(registry, identifier)
        if artifact["state"] != "EVALUATED" or artifact["use"] != "RESEARCH_ONLY":
            raise ValueError("unsupported_artifact")
        fold = artifact["folds"][-1]
        labels = (("Horizon en séances", "MAE hors échantillon, dernier bloc", "Cas évalués dans le dernier bloc")
                  if french else ("Horizon in sessions", "Out-of-sample MAE, last block", "Last-block sample size"))
        claims = [{"label": labels[0], "value": artifact["horizon"]},
                  {"label": labels[1], "value": {name: score.get("mae") for name, score in fold["scores"].items()}},
                  {"label": labels[2], "value": fold["test_count"]}]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return {"status": "unavailable", "reason": "invalid_or_incompatible_artifact"}
    status = "fallback"
    try:
        raw = await ollama_client.chat(
            'Return only {"claim_ids":[...]} using the integer IDs supplied. Choose relevant research findings.',
            json.dumps({"approved": [{"id": i, **claim} for i, claim in enumerate(claims)],
                        "language": "fr" if french else "en", "research_only": True}),
            EditorialChoice.model_json_schema(), think=False)
        order = approved_order(raw, len(claims))
        claims = [claims[i] for i in order]
        status = "validated"
    except (httpx.HTTPError, ValueError, KeyError):
        pass
    return {"status": status, "use": "RESEARCH_ONLY", "synthetic": artifact["synthetic"],
            "validated_forecast": False, "model_id": identifier, "claims": claims}
