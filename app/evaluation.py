"""Evaluation of Collector question answering on tests/fixtures/collector_qa_eval.json.

Two paths are measured on the same questions:
- answer: the service path (Financial Engine for figure questions, Qwen on cited passages otherwise);
- documentary: Qwen on retrieved passages only (the path every question took before M03).

A figure, ratio, growth or comparison answer is correct when every expected printed figure
appears in it and every citation belongs to an expected issuer; a negative question is correct
when no figure is given; a documentary one when it cites only the expected issuer and its
answer names every expected term (auditors, officers), case and accents ignored. Usage:
    python -m app.evaluation [--mode answer|documentary|both] [--out file.json]
"""

import argparse
import asyncio
import json
import re
import statistics
import time
from pathlib import Path

from app.config import PROJECT_ROOT
from app.engine.statements import fold

DATASET = PROJECT_ROOT / "tests" / "fixtures" / "collector_qa_eval.json"
YEAR = re.compile(r"^(19|20)\d{2}$")


def normalised(text):
    """Digits as comparable tokens: "1 594 799" -> "1594799", "(282 710)" -> "-282710", "16,77" -> "16.77"."""
    text = (text or "").replace(" ", " ").replace(" ", " ")
    text = re.sub(r"\(\s*(\d[\d ]*)\)", lambda m: "-" + m.group(1), text)
    text = re.sub(r"(?<![\d.,])\d{1,3}(?:([ ,])\d{3})(?:\1\d{3})*(?![\d]|,\d)",
                  lambda m: re.sub(r"[ ,]", "", m.group(0)), text)
    return re.sub(r"(\d),(\d{1,2})(?!\d)", r"\1.\2", text)


def contains(text, value):
    return bool(re.search(rf"(?<![\d.]){re.escape(value)}(?![\d])", normalised(text)))


def figures_in(text):
    return [n for n in re.findall(r"-?\d+(?:\.\d+)?", normalised(text)) if len(n.lstrip("-")) >= 4 and not YEAR.match(n)]


def score(item, result):
    text = result.get("answer") or ""
    issuers = {c.get("issuer") for c in result.get("citations", [])}
    attributed = not item["issuers"] or issuers <= set(item["issuers"])
    if item["type"] == "negative":
        return not figures_in(text), "figure given" if figures_in(text) else "abstained"
    if item["type"] == "documentary":
        if not result.get("citations"):
            return False, "no citation"
        if not attributed:
            return False, "wrong issuer"
        missing = [term for term in item["expected"] if fold(term) not in fold(text)]
        return not missing, f"missing {missing}" if missing else "cited"
    missing = [value for value in item["expected"] if not contains(text, value)]
    ok = not missing and attributed
    return ok, "exact" if ok else ("wrong issuer" if not attributed else f"missing {missing}")


async def run(mode, questions):
    from app.retrieval.corpus import CollectorCorpus, grounded_answer

    corpus = CollectorCorpus()
    rows = []
    for item in questions:
        start = time.perf_counter()
        try:
            if mode == "answer":
                result = await corpus.answer(item["question"])
            else:
                hits = corpus.search(item["question"], 6)
                result = await grounded_answer(item["question"], hits, item["issuers"])
        except Exception as exc:  # noqa: BLE001 - an evaluation records failures
            result = {"status": f"error: {type(exc).__name__}", "answer": None, "citations": []}
        seconds = time.perf_counter() - start
        ok, why = score(item, result)
        rows.append({"id": item["id"], "type": item["type"], "lang": item["lang"], "sector": item["sector"],
                     "correct": ok, "why": why, "status": result.get("status"), "seconds": round(seconds, 2),
                     "answer": (result.get("answer") or "")[:400],
                     "cited": sorted({str(c.get("issuer")) for c in result.get("citations", [])})})
        print(f"{mode:11} {item['id']:13} {'OK ' if ok else 'KO '} {seconds:6.1f}s {why}", flush=True)
    return rows


def summary(rows):
    def share(group):
        return f"{sum(r['correct'] for r in group)}/{len(group)}"

    seconds = sorted(r["seconds"] for r in rows)
    return {"accuracy": share(rows),
            "by_type": {t: share([r for r in rows if r["type"] == t]) for t in sorted({r["type"] for r in rows})},
            "by_lang": {t: share([r for r in rows if r["lang"] == t]) for t in sorted({r["lang"] for r in rows})},
            "by_sector": {t: share([r for r in rows if r["sector"] == t]) for t in sorted({r["sector"] for r in rows})},
            "latency_s": {"p50": round(statistics.median(seconds), 2),
                          "p95": round(seconds[min(len(seconds) - 1, int(0.95 * len(seconds)))], 2),
                          "max": seconds[-1]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["answer", "documentary", "both"], default="both")
    parser.add_argument("--only", help="Regular expression on question ids")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    questions = json.loads(DATASET.read_text(encoding="utf-8"))["questions"]
    if args.only:
        questions = [q for q in questions if re.search(args.only, q["id"])]
    report = {}
    for mode in (["answer", "documentary"] if args.mode == "both" else [args.mode]):
        rows = asyncio.run(run(mode, questions))
        report[mode] = {"summary": summary(rows), "questions": rows}
        print(json.dumps({mode: report[mode]["summary"]}, ensure_ascii=False, indent=1), flush=True)
    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
