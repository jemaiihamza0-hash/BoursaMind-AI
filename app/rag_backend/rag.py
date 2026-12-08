"""Small, local PDF RAG prototype. Not a financial-statement extraction engine."""
import hashlib
from collections import Counter
import json
import math
import os
import re
import sqlite3
from pathlib import Path
import httpx
import pymupdf as fitz
from .ollama_client import BASE
from app.config import DOCUMENT_DIR, RAG_INDEX, FINANCIAL_DB
from .retrieval import cached_index, hybrid_rank
from starlette.concurrency import run_in_threadpool

ROOT = Path(__file__).resolve().parent.parent
DOC_DIR = DOCUMENT_DIR
INDEX_FILE = RAG_INDEX
EMBED_MODEL = os.getenv('OLLAMA_EMBED_MODEL', 'qwen3-embedding:0.6b')


def structured_page_metadata() -> dict[tuple[str, int], dict]:
    """Project native VERIFIED statement identity onto RAG pages, read-only."""
    path = FINANCIAL_DB
    if not path.exists():
        return {}
    result = {}
    try:
        connection = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
        try:
            payloads = connection.execute("SELECT payload FROM financial_documents").fetchall()
        finally:
            connection.close()
        for (payload,) in payloads:
            extraction = json.loads(payload)
            for obs in extraction.get("observations", []):
                if obs.get("status") != "VERIFIED":
                    continue
                key = (obs["source"]["filename"], int(obs["source"]["page"]))
                item = result.setdefault(key, {"companies": set(), "years": set(), "scopes": set(), "metrics": set()})
                item["companies"].add(obs["company"])
                item["years"].add(int(obs["period"][:4]))
                item["scopes"].add(obs["scope"])
                item["metrics"].add(obs["metric"])
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return {}
    return result


def split_page(text: str, size: int = 1100, overlap: int = 180) -> list[str]:
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = max(text.rfind('\n', start + 500, end), text.rfind('. ', start + 500, end))
            if boundary > start:
                end = boundary + 1
        chunks.append(text[start:end].strip())
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return [c for c in chunks if len(c) >= 35]


def extract_pdf(path: Path) -> list[dict]:
    records = []
    with fitz.open(path) as pdf:
        for page_index, page in enumerate(pdf):
            text = page.get_text('text', sort=True)
            clean_text = re.sub(r'\s+', ' ', text).strip()
            if len(clean_text) < 200:
                continue
            for chunk_index, chunk in enumerate(split_page(text)):
                records.append({'file': path.name, 'page': page_index + 1,
                                'chunk': chunk_index, 'text': chunk})
    return records


async def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    async with httpx.AsyncClient(timeout=180) as client:
        response = await client.post(f'{BASE}/api/embed', json={'model': EMBED_MODEL, 'input': texts})
        response.raise_for_status()
        vectors = response.json()['embeddings']
    if len(vectors) != len(texts):
        raise ValueError('Embedding count mismatch')
    return vectors


def reusable_embeddings() -> dict:
    try:
        previous = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        if previous["embedding_model"] == EMBED_MODEL:
            return {row["text"]: row["embedding"] for row in previous["records"]}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


async def build_index() -> dict:
    paths = sorted(DOC_DIR.glob('*.pdf'))
    if not paths:
        raise ValueError(f'No PDF documents found in {DOC_DIR}')
    records = []
    document_hashes = {}
    for path in paths:
        with path.open('rb') as document:
            original_hash = hashlib.file_digest(document, 'sha256').hexdigest()
        records.extend(extract_pdf(path))
        with path.open('rb') as document:
            if hashlib.file_digest(document, 'sha256').hexdigest() != original_hash:
                raise ValueError(f'PDF changed during ingestion: {path.name}')
        document_hashes[path.name] = original_hash
    if not records:
        raise ValueError('No PDF pages contain at least 200 characters of normalized text. Scanned PDFs need OCR and manual validation.')
    cached = reusable_embeddings()
    missing = list(dict.fromkeys(row["text"] for row in records if row["text"] not in cached))
    for start in range(0, len(missing), 8):
        batch = missing[start:start + 8]
        cached.update(zip(batch, await embed_texts(batch), strict=True))
    for row in records:
        row["embedding"] = cached[row["text"]]
    INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = INDEX_FILE.with_suffix('.tmp')
    temp.write_text(json.dumps({'embedding_model': EMBED_MODEL, 'records': records,
                                'document_hashes': document_hashes}, ensure_ascii=False), encoding='utf-8')
    temp.replace(INDEX_FILE)
    return {'documents': len(paths), 'chunks': len(records), 'embedded_texts': len(missing), 'index_path': str(INDEX_FILE)}


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError('Embedding dimension mismatch')
    denominator = math.sqrt(sum(x*x for x in a)) * math.sqrt(sum(y*y for y in b))
    return sum(x*y for x,y in zip(a,b)) / denominator if denominator else 0.0


async def retrieve(question: str, top_k: int = 4, *, allowed_hashes: set[str] | None = None) -> list[dict]:
    if not INDEX_FILE.exists():
        raise FileNotFoundError('No RAG index: run python -m app.ingest first')
    index, documents, frequency = await run_in_threadpool(cached_index, INDEX_FILE)
    if index['embedding_model'] != EMBED_MODEL:
        raise ValueError('Embedding model changed; rebuild the index')
    records = index['records']
    page_metadata = structured_page_metadata()
    records = [row | page_metadata.get((row["file"], row["page"]), {}) for row in records]
    if allowed_hashes is not None:
        hashes = index.get("document_hashes", {})
        pairs = [(row, doc) for row, doc in zip(records, documents, strict=True)
                 if hashes.get(row["file"]) in allowed_hashes]
        if not pairs:
            return []
        records, documents = zip(*pairs)
        frequency = Counter(word for document in documents for word in document)
    from .financial_query import parse_financial_query, metadata_preferred_records
    parsed = parse_financial_query(question)
    if parsed.ambiguous_scope or parsed.unsupported:
        return []
    preferred = metadata_preferred_records(list(records), parsed)
    preferred_ids = {id(row) for row in preferred}
    filtered = [(row, doc) for row, doc in zip(records, documents, strict=True) if id(row) in preferred_ids]
    has_constraints = bool(parsed.companies or parsed.years or parsed.scope)
    if filtered:
        records, documents = zip(*filtered)
        frequency = Counter(word for document in documents for word in document)
    elif has_constraints:
        return []
    query_vector = (await embed_texts([question]))[0]
    vector_scores = [cosine(query_vector, row['embedding']) for row in records]
    return hybrid_rank(question, records, documents, frequency, vector_scores, max(1, top_k),
                       preferred_metrics=parsed.metrics)
