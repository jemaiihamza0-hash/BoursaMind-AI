"""Immutable research artifacts, verified without executing serialized code."""
import hashlib
import json
from pathlib import Path
import re

STATES = {"EXPERIMENTAL", "EVALUATED", "VALIDATED", "REJECTED", "RETIRED"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, default=str).encode()


def save_evaluation(root, dataset, folds, *, configuration):
    if not folds:
        raise ValueError("evaluation_required")
    body = {"state": "EVALUATED", "use": "RESEARCH_ONLY", "synthetic": dataset.synthetic,
            "dataset_version": dataset.version, "security": dataset.security, "horizon": dataset.horizon,
            "task": dataset.task, "configuration": configuration, "folds": folds}
    identifier = hashlib.sha256(canonical(body)).hexdigest()
    Path(root).mkdir(parents=True, exist_ok=True)
    with (Path(root) / f"{identifier}.json").open("xb") as out:
        out.write(canonical(body))
    return identifier


def read_artifact(root, identifier):
    if not re.fullmatch("[0-9a-f]{64}", identifier):
        raise ValueError("invalid_model_identity")
    data = (Path(root) / f"{identifier}.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != identifier:
        raise ValueError("model_artifact_checksum_mismatch")
    artifact = json.loads(data)
    if artifact.get("state") not in STATES:
        raise ValueError("invalid_model_state")
    return artifact


def production_prediction(root, identifier, security, horizon):
    try:
        artifact = read_artifact(root, identifier)
    except (OSError, ValueError):
        return {"status": "unavailable", "reason": "invalid_or_missing_artifact"}
    if (artifact.get("security"), artifact.get("horizon")) != (security, horizon):
        return {"status": "unavailable", "reason": "incompatible_security_or_horizon"}
    if artifact.get("synthetic") or artifact.get("use") == "RESEARCH_ONLY" or artifact["state"] != "VALIDATED":
        return {"status": "unavailable", "reason": "research_only_or_unvalidated"}
    # Authentic validation and an authenticated promotion authority are mandatory.
    return {"status": "unavailable", "reason": "no_authenticated_validation_authority"}
