"""Local, operator-pinned chat release selection. Research cards cannot activate a model."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re

HEX = re.compile(r"[a-f0-9]{64}")
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9/._:-]{0,127}")


def candidate_release():
    path = Path(os.getenv("BOURSAMIND_CHAT_RELEASE_FILE", ""))
    expected = os.getenv("BOURSAMIND_CHAT_RELEASE_SHA256", "")
    if not path.is_absolute() or not HEX.fullmatch(expected):
        return None
    try:
        with path.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536 or sha256(data).hexdigest() != expected:
            return None
        receipt = json.loads(data)
        model, digest = receipt["model"], receipt["ollama_sha256"]
        counts = [receipt[key] for key in ("evaluated", "schema_valid", "baseline_correct",
                                           "candidate_correct", "unsupported_claims",
                                           "abstention_cases", "correct_abstentions")]
        if any(type(value) is not int for value in counts):
            return None
        total, schema, baseline, exact, unsupported, abstention, abstained = counts
        if (receipt["schema"] != "boursamind.chat-release.v1" or receipt["decision"] != "approved_by_operator"
                or receipt["authorized_independent_evidence"] is not True or receipt["synthetic_only"] is not False
                or receipt["verifier_regression_passed"] is not True or total < 30
                or not 0 <= baseline < exact <= total or not exact <= schema <= total
                or schema * 100 < 95 * total or exact * 100 < 80 * total or unsupported != 0
                or not 5 <= abstention <= total or not 0 <= abstained <= abstention
                or 100 * abstained < 80 * abstention
                or receipt["adapter_sha256"] != receipt["reproduced_adapter_sha256"]
                or not all(HEX.fullmatch(receipt[name]) for name in (
                    "adapter_sha256", "base_checkpoint_sha256", "dataset_sha256"))
                or not MODEL.fullmatch(model) or not HEX.fullmatch(digest)
                or not HEX.fullmatch(receipt["benchmark_sha256"])):
            return None
        return model, digest
    except (OSError, ValueError, TypeError, KeyError):
        return None
