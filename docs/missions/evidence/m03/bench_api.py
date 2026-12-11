"""Latence de l'API (médiane et p95 sur 20 appels) : python bench_api.py BASE KEY"""
import json
import statistics
import sys
import time

import httpx

base, key = sys.argv[1], sys.argv[2]
client = httpx.Client(base_url=base, headers={"X-API-Key": key}, timeout=60)
paths = {
    "documents p1 (200)": "/api/documents?limit=200",
    "documents p12 (200)": "/api/documents?limit=200&offset=2200",
    "documents recherche": "/api/documents?q=Document%2012&limit=50",
    "document": "/api/documents/doc-01234",
    "versions": "/api/documents/doc-01234/versions",
    "texte": "/api/documents/doc-00003/text",
    "changes 0 (1000)": "/api/changes?cursor=0&limit=1000",
    "changes 44000 (200)": "/api/changes?cursor=44000&limit=200",
    "jobs": "/api/jobs",
    "sources": "/api/sources",
    "overview": "/api/overview",
}
result = {}
for name, path in paths.items():
    samples = []
    for _ in range(20):
        started = time.perf_counter()
        response = client.get(path)
        samples.append((time.perf_counter() - started) * 1000)
        response.raise_for_status()
    samples.sort()
    result[name] = {"median_ms": round(statistics.median(samples), 1), "p95_ms": round(samples[18], 1)}
print(json.dumps(result, indent=1, ensure_ascii=False))
