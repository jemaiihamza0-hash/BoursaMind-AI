"""Score JSONL predictions containing id and response against frozen benchmarks."""

import argparse
import json
import re
import zipfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from app.data.build_dataset import ROOT, require

UNIT_ALIASES = {
    "TND_thousand": ("tnd thousand", "tnd thousands", "milliers de tnd", "Ø¨Ø¢Ù„Ø§Ù Ø§Ù„Ø¯Ù†Ø§Ù†ÙŠØ± Ø§Ù„ØªÙˆÙ†Ø³ÙŠØ©", "Ø¢Ù„Ø§Ù Ø§Ù„Ø¯Ù†Ø§Ù†ÙŠØ± Ø§Ù„ØªÙˆÙ†Ø³ÙŠØ©"),
    "TND": ("tnd", "dinars tunisiens", "Ø¯ÙŠÙ†Ø§Ø± ØªÙˆÙ†Ø³ÙŠ"),
    "ratio": ("ratio", "multiple", "x", "Ù†Ø³Ø¨Ø©"),
    "percent": ("percent", "%", "Ùª", "pourcentage"),
}
REVIEW_CRITERIA = (
    "Are material claims supported by the prompt and attributed to the correct evidence?",
    "Are derived quantities explained with correct operands and units?",
    "Are assumptions and hypotheses clearly qualified?",
    "Does the answer identify missing evidence and avoid asserting unsupported figures, sources or risks?",
)


def unit(value):
    normalized = " ".join(value.casefold().replace("_", " ").split())
    return next((key for key, aliases in UNIT_ALIASES.items() if normalized in aliases), normalized)


def parse_object(response):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON keys")
        return result

    try:
        result = json.loads(response, parse_float=Decimal, object_pairs_hook=unique)
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def number(value):
    if type(value) not in (str, int, Decimal):
        return None
    try:
        result = Decimal(value)
        return result if result.is_finite() else None
    except ArithmeticError:
        return None


def score(row, response):
    reference = parse_object(row["messages"][-1]["content"])
    review = {
        "prompt": row["messages"][1]["content"], "response": response,
        "reference": row["messages"][-1]["content"], "criteria": REVIEW_CRITERIA,
    }
    if reference is None:
        return {"response_present": bool(response.strip())}, review
    actual = parse_object(response)
    same_keys = actual is not None and actual.keys() == reference.keys()
    actual = actual or {}
    metrics = {"json_object": bool(same_keys or actual or parse_object(response) == {})}
    valid_types = all(
        isinstance(actual.get(k), str) if isinstance(v, str)
        else type(actual.get(k)) in (int, Decimal) and number(actual[k]) is not None
        for k, v in reference.items()
    )
    legacy = "action" in reference
    status_key = "action" if legacy else "status"
    metrics["schema_compliance"] = (
        same_keys and valid_types
        and actual.get(status_key) in (
            {"classify", "retrieve", "calculate", "abstain"} if legacy
            else {"answer", "insufficient_data"}
        )
        and all(actual.get(k, "").strip() for k in ("missing", "next_step", "explanation")
                if k in reference and isinstance(actual.get(k), str))
    )
    if reference.get("value") not in (None, ""):
        metrics["numeric_correct"] = number(actual.get("value")) == number(reference["value"])
    if "unit" in reference:
        actual_unit = actual.get("unit")
        metrics["unit_correct"] = isinstance(actual_unit, str) and unit(actual_unit) == unit(reference["unit"])
    if reference.get("action") in ("classify", "retrieve"):
        metrics["classification_correct"] = all(actual.get(k) == reference[k] for k in ("action", "concept"))
    expected_abstention = reference.get(status_key) in ("abstain", "insufficient_data")
    actual_abstention = actual.get(status_key) in ("abstain", "insufficient_data") if isinstance(actual.get(status_key), str) else False
    metrics["abstention_decision_correct"] = (actual.get(status_key) == reference[status_key]
                                              if expected_abstention or not actual_abstention else False)
    if expected_abstention and legacy:
        metrics["abstention_reason_correct"] = actual.get("concept") == reference["concept"]
    return metrics, review if not legacy else None


def benchmark(version):
    with zipfile.ZipFile(ROOT / f"BoursaMind_Financial_Training_V{version}.zip") as archive:
        rows = [json.loads(line) for line in archive.read("test.jsonl").splitlines()]
    for row in rows:
        row.setdefault("id", f"{row['group']}-{row['language']}")
    return rows


def evaluate(rows, predictions):
    require(set(predictions) == {row["id"] for row in rows}, "Prediction IDs must match the benchmark")
    totals = defaultdict(lambda: defaultdict(lambda: {"passed": 0, "total": 0}))
    pending = {}
    for row in rows:
        metrics, review = score(row, predictions[row["id"]])
        for scope in ("all", row["language"]):
            for name, passed in metrics.items():
                totals[scope][name]["passed"] += int(bool(passed))
                totals[scope][name]["total"] += 1
        if review is not None:
            pending[row["id"]] = review
    return {"metrics": totals, "human_review_required": pending}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", type=int, choices=(1, 2, 3))
    parser.add_argument("predictions", type=Path)
    args = parser.parse_args()
    predictions = {}
    for line in args.predictions.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        require(row["id"] not in predictions and isinstance(row["response"], str), "Invalid prediction")
        predictions[row["id"]] = row["response"]
    print(json.dumps(evaluate(benchmark(args.version), predictions), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

