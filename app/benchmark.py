"""Latency of the reading paths while the worker imports, on a copy of a corpus.

    python -m app.benchmark run --root <copy> [--documents 40] [--rounds 3] [--generation 4] [--out f.json]

The root must be a copy made for the benchmark: it must hold a BENCHMARK_COPY file, and it is
never the configured corpus nor under a protected storage root. Two phases measure the same
requests, first without import, then while a separate worker process ingests `--documents`
documents built from the copy's own pages (served by an in-memory Collector: Collector text
first, real embeddings, real vector writes under the store lock, as in production). Classes:
- search      retrieval only (question embedding, filtered vector query, reranking);
- figure      Financial Engine answers (no model);
- generation  documentary answers by the local model (`--generation` per phase; 0 to skip).
Each reports count, p50, p95, p99 and max in seconds (nearest rank); the import reports its
throughput. Latencies depend on the machine and on other Ollama users: record both with results.
"""

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

from app.config import COLLECTOR_CONFIG, COLLECTOR_ROOT, PROTECTED_ROOTS, STORAGE_ROOT

MARKER = "BENCHMARK_COPY"
DATASET = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "collector_qa_eval.json"
BENCH_COLLECTOR = "https://benchmark.invalid"


def guarded(root):
    root = Path(root).resolve()
    forbidden = [Path(COLLECTOR_ROOT).resolve(), Path(STORAGE_ROOT).resolve(), *(Path(p).resolve() for p in PROTECTED_ROOTS)]
    if any(root == path or path in root.parents for path in forbidden):
        raise SystemExit(f"{root} is a configured or protected root: copy it elsewhere first")
    if not (root / MARKER).is_file():
        raise SystemExit(f"{root} has no {MARKER} file: the benchmark runs only on a copy made for it")
    return root


def percentile(values, share):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)] if ordered else None


def summary(samples):
    return {name: {"count": len(values), "p50": percentile(values, .5), "p95": percentile(values, .95),
                   "p99": percentile(values, .99), "max": max(values) if values else None}
            for name, values in samples.items()}


# --- import side (separate process) -------------------------------------------------------------

def source_documents(root, count):
    """Page texts of `count` published documents of the copy, the material of the import."""
    from app.engine.store import read_pages
    from app.retrieval.corpus import CollectorCorpus
    from app.retrieval.vector_store import StoreReader

    corpus = CollectorCorpus(root=root)
    reader = StoreReader(root / "vectors")
    chosen = []
    for content, meta in sorted(corpus.published().items(), key=lambda item: item[1]["id"]):
        if meta.get("kind") != "pdf":
            continue
        pages = [(page, text) for page, text in read_pages(reader, content) if page and text.strip()]
        if 3 <= len(pages) <= 80:
            chosen.append(pages)
        if len(chosen) == count:
            break
    return chosen


def ingest(root, count):
    import httpx

    from app.config import OLLAMA_EMBED_URL
    from app.ingestion.catalog import IngestionCatalog
    from app.ingestion.collector_sync import CollectorSync, InteractivePriority, digest, embed_texts
    from app.retrieval.vector_store import open_persistent_client, store_lock

    documents, events = {}, []
    texts = {}
    for index, pages in enumerate(source_documents(root, count)):
        ident = f"benchmark-{index:04d}"
        body = "\n\n".join(text for _, text in pages).encode()
        documents[ident] = {"id": ident, "source_id": "benchmark", "url": f"{BENCH_COLLECTOR}/{ident}.pdf",
                            "kind": "pdf", "version_id": "v1", "sha256": digest(body), "size": len(body),
                            "extraction_status": "done", "title": ident}
        texts[ident] = json.dumps({"document_id": ident, "version_id": "v1", "status": "done",
                                   "text": body.decode(), "metadata": {"pages": len(pages)},
                                   "pages": [{"page": i + 1, "text": text} for i, (_, text) in enumerate(pages)]}).encode()
        events.append({"document_id": ident, "version_id": "v1", "event": "document.extracted"})

    def collector(request):
        path = request.url.path
        if path == "/api/documents":
            items = list(documents.values())
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            return httpx.Response(200, json={"total": len(items), "items": items[offset:offset + limit]})
        if path == "/api/changes":
            cursor = int(request.url.params["cursor"])
            items = [dict(event, cursor=i + 1) for i, event in enumerate(events) if i + 1 > cursor][:20]
            return httpx.Response(200, json={"items": items, "next_cursor": items[-1]["cursor"] if items else cursor})
        ident = path.split("/")[3]
        if path.endswith("/text"):
            return httpx.Response(200, content=texts[ident])
        if path.endswith("/file"):
            return httpx.Response(404)
        return httpx.Response(200, json=documents[ident])

    config = json.loads(Path(COLLECTOR_CONFIG).read_text(encoding="utf-8"))
    config.setdefault("provider", {})["scope_key"] = BENCH_COLLECTOR
    started = time.perf_counter()
    with httpx.Client(transport=httpx.MockTransport(collector)) as http, \
            httpx.Client(timeout=180, trust_env=False) as ollama:
        sync = CollectorSync(IngestionCatalog(root / "ingestion_catalog.sqlite"),
                             open_persistent_client(root / "vectors"), BENCH_COLLECTOR, http, config,
                             lambda batch: embed_texts(ollama, batch, OLLAMA_EMBED_URL),
                             ocr_cache=root / "ocr_cache", lock=lambda: store_lock(root / "vectors"),
                             isolate=True, priority=InteractivePriority(root / "interactive.priority"),
                             reopen=lambda: open_persistent_client(root / "vectors", fresh=True))
        passes = 0
        while passes < 50:
            passes += 1
            sync.sync_once()
            if not sync.status().get("pending_events") and _published(sync) >= len(documents):
                break
    print(json.dumps({"documents": len(documents), "published": _published(sync),
                      "seconds": round(time.perf_counter() - started, 1), "passes": passes}), flush=True)


def _published(sync):
    with sync.catalog.connect() as db:
        return db.execute("SELECT COUNT(*) FROM collector_documents WHERE document LIKE 'benchmark-%' "
                          "AND status='published'").fetchone()[0]


# --- reading side ---------------------------------------------------------------------------------

def questions():
    items = json.loads(DATASET.read_text(encoding="utf-8"))["questions"]
    figures = [q["question"] for q in items if q["type"] in {"figure", "ratio", "growth", "comparison"}]
    documentary = [q["question"] for q in items if q["type"] == "documentary"]
    return [q["question"] for q in items], figures, documentary


async def measure(corpus, rounds, generation, stop=lambda: False, first=0):
    from starlette.concurrency import run_in_threadpool

    every, figures, documentary = questions()
    samples = {"search": [], "figure": [], "generation": []}
    for _ in range(rounds):
        for question in every:
            start = time.perf_counter()
            await run_in_threadpool(corpus.search, question, 6)
            samples["search"].append(round(time.perf_counter() - start, 3))
        for question in figures:
            start = time.perf_counter()
            await corpus.answer(question)
            samples["figure"].append(round(time.perf_counter() - start, 3))
        if stop():
            break
    for index in range(first, first + generation):
        question = documentary[index % len(documentary)]
        start = time.perf_counter()
        await corpus.answer(question)
        samples["generation"].append(round(time.perf_counter() - start, 3))
    return samples


def run(root, documents, rounds, generation):
    from app.retrieval.corpus import CollectorCorpus

    corpus = CollectorCorpus(root=root)
    report = {"root": str(root), "documents": documents, "rounds": rounds, "cpu_count": os.cpu_count()}
    asyncio.run(corpus.answer("Quel est le PNB de la BIAT en 2025 ?"))  # warm caches and models
    if generation:
        asyncio.run(corpus.answer(questions()[2][-1]))  # load the chat model before timing it
    report["idle"] = summary(asyncio.run(measure(corpus, rounds, generation)))
    worker = subprocess.Popen([sys.executable, "-m", "app.benchmark", "ingest", "--root", str(root),
                               "--documents", str(documents)], stdout=subprocess.PIPE, text=True)
    started = time.perf_counter()
    samples = {"search": [], "figure": [], "generation": []}
    # Measure for as long as the import lasts (at least one round); one documentary answer per
    # round until `generation` of them were timed.
    while True:
        done = len(samples["generation"])
        part = asyncio.run(measure(corpus, 1, 1 if done < generation else 0,
                                   stop=lambda: worker.poll() is not None, first=done))
        for name, values in part.items():
            samples[name] += values
        if worker.poll() is not None:
            break
    output, _ = worker.communicate()
    report["during_import"] = summary(samples)
    report["import"] = json.loads(output.strip().splitlines()[-1]) if output.strip() else {"error": worker.returncode}
    report["import"]["measured_seconds"] = round(time.perf_counter() - started, 1)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=["run", "ingest"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--documents", type=int, default=40)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--generation", type=int, default=4)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    root = guarded(args.root)
    if args.operation == "ingest":
        ingest(root, args.documents)
        return
    report = run(root, args.documents, args.rounds, args.generation)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
