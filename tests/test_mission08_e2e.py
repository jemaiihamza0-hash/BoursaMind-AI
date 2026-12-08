"""Live certification with real OCR, Ollama and isolated persistence."""
import sqlite3
import subprocess
import sys
from hashlib import sha256

import chromadb
import pymupdf
import pytest

from app.ingestion import chroma_ingest, document_pipeline, ingestion_service
from app.ingestion.ingestion_catalog import IngestionCatalog
from app.ingestion.tracked_ingest import verify_vector_integrity


def test_live_ingestion_and_restart(tmp_path, monkeypatch):
    for module in (chroma_ingest, ingestion_service):
        monkeypatch.setattr(module, "DOCUMENT_DIR", tmp_path)
    monkeypatch.setattr(chroma_ingest, "VECTOR_PATH", tmp_path / "vectors")
    monkeypatch.setattr(document_pipeline, "OCR_CACHE", tmp_path / "ocr")
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    catalog.initialize()
    monkeypatch.setattr(ingestion_service, "CATALOG_PATH", catalog.database)
    client = chromadb.PersistentClient(path=str(chroma_ingest.VECTOR_PATH))
    collection = client.create_collection(chroma_ingest.COLLECTION)
    path = tmp_path / "ABC_etats-financiers-individuels-2024.pdf"
    with pymupdf.open() as document, pymupdf.open() as image_document:
        for index in range(10):
            document.new_page().insert_text((40, 80), f"Etats financiers individuels 2024 en TND. Section native {index}.")
        scan = image_document.new_page()
        scan.insert_text((40, 80), "Etats financiers individuels 2024 en TND", fontsize=19)
        scan.insert_text((40, 110), "Total des actifs                         123 456", fontsize=19)
        page = document.new_page()
        page.insert_image(page.rect, stream=scan.get_pixmap(dpi=150).tobytes("png"))
        document.save(path)
    digest = document_pipeline.file_sha256(path)
    preview = ingestion_service.ingest_document(path)
    assert preview["to_add"] > 8
    assert collection.count() == 0 and catalog.get(digest) is None
    add = type(collection).add

    def interrupt(self, *args, **kwargs):
        add(self, *args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(type(collection), "add", interrupt)
        with pytest.raises(KeyboardInterrupt):
            ingestion_service.ingest_document(path, dry_run=False)
    partial = set(collection.get()["ids"])
    assert len(partial) == 8 and catalog.get(digest)["status"] == "processing"
    with pytest.raises(RuntimeError):
        verify_vector_integrity(path, digest)
    result = ingestion_service.ingest_document(path, dry_run=False)
    records = chroma_ingest.chunks_from_pdf(path)
    stored = collection.get(include=["embeddings"])
    assert partial < set(stored["ids"]) == {chroma_ingest.chunk_id(row) for row in records}
    assert len(stored["ids"]) == len(records) == preview["to_add"]
    assert stored["embeddings"].shape == (len(records), 1024)
    assert result["added"] == len(records) - len(partial)
    assert result["catalog_status"] == "indexed"
    assert catalog.get(digest)["chunks"] == verify_vector_integrity(path, digest)
    assert ingestion_service.ingest_document(path, dry_run=False)["status"] == "already_indexed"
    assert {row["extraction_method"] for row in records} == {"native", "ocr"}
    assert any(row["extraction_method"] == "ocr" and "123 456" in row["text"] for row in records)
    assert list((tmp_path / "ocr").glob("*.tsv"))
    assert all(row["financial_scope"] == "standalone" and not row["scope_certified"] for row in records)
    with catalog.connect() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert document_pipeline.file_sha256(path) == digest
    print(f"Chunks: {len(partial)} partial, {len(records)} final, 1024 dimensions per embedding")


def test_interprocess_lock(tmp_path, monkeypatch):
    from app.ingestion import tracked_ingest

    monkeypatch.setattr(chroma_ingest, "VECTOR_PATH", tmp_path)
    catalog = IngestionCatalog(tmp_path / "catalog.sqlite")
    lock = sqlite3.connect(tmp_path / "ingestion-lock.sqlite")
    lock.execute("BEGIN EXCLUSIVE")
    script = """
import sys
from pathlib import Path
from app.ingestion import tracked_ingest as t
t.chroma_ingest.VECTOR_PATH = Path(sys.argv[1])
try:
    t.ingest_tracked('unused.pdf', t.IngestionCatalog('unused.sqlite'), dry_run=False)
except t.IngestionBusy:
    sys.exit(0)
sys.exit(1)
"""
    try:
        subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=20)
    finally:
        lock.close()
    monkeypatch.setattr(tracked_ingest, "_ingest_tracked", lambda *a, **kw: "acquired")
    assert tracked_ingest.ingest_tracked("unused.pdf", catalog, dry_run=False) == "acquired"


def test_admin_authorization_and_input(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.ingestion import ingestion_admin_api as api
    from app.rag_backend import control_session as session, financial_review_api as review

    tokens = {role: role.ljust(48, "x") for role in sorted(session.ROLES)}
    policy = {"tokens": {sha256(token.encode()).hexdigest(): {"subject": role, "role": role}
                         for role, token in tokens.items()}}
    monkeypatch.setattr(session, "load_http_policy", lambda: policy)
    monkeypatch.setattr(review, "load_http_policy", lambda: policy)
    monkeypatch.setattr(session, "sessions", {})
    monkeypatch.setattr(api, "DOCUMENT_DIR", tmp_path)
    (tmp_path / "fake.pdf").write_bytes(b"not a PDF")
    app = FastAPI()
    app.include_router(session.router)
    app.include_router(api.create_router(review.authorization({"administrator"})))
    client = TestClient(app, base_url="http://localhost:8001")
    csrf = {"origin": session.ORIGIN, "x-control-csrf": "1"}
    endpoint = "/admin/ingestion/preview"
    body = {"filename": "fake.pdf"}
    assert client.post(endpoint, json=body).status_code == 401
    for role in ("reviewer", "observer"):
        assert client.post(endpoint, json=body, headers={"Authorization": f"Bearer {tokens[role]}"}).status_code == 403
    login = client.post("/admin/session/login", json={"token": tokens["administrator"]}, headers=csrf)
    assert login.status_code == 204
    client.cookies.clear()
    client.cookies.set(session.COOKIE, login.cookies[session.COOKIE])
    for route in (endpoint, "/admin/ingestion/run"):
        assert client.post(route, json=body).status_code == 403
        assert client.post(route, json=body, headers=csrf | {"origin": "http://example.test"}).status_code == 403
    def inspect(path, *, dry_run):
        document_pipeline.inspect_document(path)

    monkeypatch.setattr(api.ingestion_service, "ingest_document", inspect)
    assert client.post(endpoint, json=body, headers=csrf).status_code == 422
    assert client.post(endpoint, json={"filename": "../fake.pdf"}, headers=csrf).status_code == 422

    def fail(*args, **kwargs):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(api.ingestion_service, "ingest_document", fail)
    response = client.post(endpoint, json=body, headers=csrf)
    assert response.status_code == 503 and "private diagnostic" not in response.text
