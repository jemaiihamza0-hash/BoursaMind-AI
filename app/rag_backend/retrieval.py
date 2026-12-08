"""Lexical scoring and page-diverse fusion over the local vector index."""
from collections import Counter
from functools import lru_cache
import json
import math
import re
import unicodedata


def tokens(text):
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", text)
    return re.findall(r"[a-z0-9]+", text)


@lru_cache(maxsize=2)
def read_index(path, signature):
    index = json.loads(path.read_text(encoding="utf-8"))
    documents = [Counter(tokens(row["text"])) for row in index["records"]]
    frequency = Counter(word for document in documents for word in document)
    return index, documents, frequency


def cached_index(path):
    stat = path.stat()
    return read_index(path, (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size))


def hybrid_rank(question, records, docs, frequency, vector_scores, limit, *, preferred_metrics=()):
    query = sorted(set(tokens(question)))
    n = len(records)
    avg = sum(sum(doc.values()) for doc in docs) / max(n, 1) or 1
    lexical = []
    for doc in docs:
        norm = 1.2 * (0.25 + 0.75 * sum(doc.values()) / avg)
        score = sum(math.log1p((n - frequency[w] + .5) / (frequency[w] + .5))
                    * doc[w] * 2.2 / (doc[w] + norm) for w in query if doc[w])
        lexical.append(score)
    scores = Counter()
    for weight, pairs in ((1.0, enumerate(vector_scores)),
                          (0.85, ((i, score) for i, score in enumerate(lexical) if score > 0))):
        for rank, (i, _) in enumerate(sorted(pairs, key=lambda pair: -pair[1]), 1):
            scores[i] += weight / (20 + rank)
    # A small deterministic boost makes an explicitly requested bilingual
    # accounting metric win close semantic ties without replacing RRF.
    if preferred_metrics:
        from .financial_query import METRIC_ALIASES, normalized_text
        for i, row in enumerate(records):
            text = normalized_text(row.get("text", ""))
            exact = set(row.get("metrics", ())).intersection(preferred_metrics)
            if exact:
                scores[i] += 0.08
            elif any(any(normalized_text(alias) in text for alias in METRIC_ALIASES.get(metric, (metric,)))
                     for metric in preferred_metrics):
                scores[i] += 0.02
    seen, results = set(), []
    for i, score in scores.most_common():
        row = records[i]
        page = row["file"], row["page"]
        if page in seen:
            continue
        seen.add(page)
        results.append({key: row[key] for key in ("file", "page", "text")} | {"score": round(score, 6)})
        if len(results) >= limit:
            break
    return results
