"""Compatibilité réelle du connecteur BoursaMind AI (app/ingestion/collector_sync.py) avec
le nouveau Collector Pro local. Catalogue et base vectorielle temporaires ; embeddings
factices déterministes (aucun appel Ollama) ; aucune donnée AI existante n'est touchée.

usage : python ai_compat.py COLLECTOR_URL ROOT ENV_FILE"""
import hashlib
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

import httpx

sys.path.insert(0, "C:/Users/LENOVO/Desktop/boursamindAI")
from app.config import STORAGE_ROOT, VECTOR_ROOT  # noqa: E402
from app.ingestion.collector_sync import CollectorSync  # noqa: E402
from app.ingestion.ingestion_catalog import IngestionCatalog  # noqa: E402
from app.vector_store import open_persistent_client  # noqa: E402

collector, root, env_file = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3])
for protected in (STORAGE_ROOT.resolve(), VECTOR_ROOT.resolve()):
    assert not (root == protected or root.is_relative_to(protected) or protected.is_relative_to(root))
key = next(line.split("=", 1)[1] for line in env_file.read_text().splitlines()
           if line.startswith("READER_API_KEY="))
config = json.loads(Path("C:/Users/LENOVO/Desktop/boursamindAI/config/collector_sync.json").read_text())


def embed(texts):
    vectors = []
    for text in texts:
        digest = hashlib.sha256(text.encode()).digest()
        vectors.append([b / 255 for b in digest[:16]])
    return vectors


root.mkdir(parents=True, exist_ok=True)
with httpx.Client(timeout=60, trust_env=False, headers={"X-API-Key": key}) as http:
    sync = CollectorSync(IngestionCatalog(root / "ingestion_catalog.sqlite"),
                         open_persistent_client(root / "vectors"), collector, http, config, embed,
                         ocr_cache=root / "ocr_cache", ocr_workers=1)
    inventory = sync.inventory()
    cursor = sync.sync()
    db = sqlite3.connect(root / "ingestion_catalog.sqlite")
    statuses = dict(db.execute("SELECT status, count(*) FROM collector_documents GROUP BY status").fetchall())
    methods = {}
    for (evidence,) in db.execute("SELECT detail FROM collector_attempts"):
        for method, count in (json.loads(evidence).get("methods") or {}).items():
            methods[method] = methods.get(method, 0) + count
    quarantines = db.execute("SELECT document, status, detail FROM collector_attempts "
                             "WHERE status LIKE 'quarantined%' LIMIT 10").fetchall()
    print(json.dumps({"inventory": inventory, "cursor": cursor, "statuses": statuses,
                      "page_methods": methods, "quarantines": quarantines}, ensure_ascii=False, indent=1))
