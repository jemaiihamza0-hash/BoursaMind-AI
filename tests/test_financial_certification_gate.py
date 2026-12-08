import ast
import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from tests.test_financial_final_api import api
from tests.test_financial_contract_evidence import historical


def test_inventory(api):
    paths = api.get("/openapi.json").json()["paths"]
    routes = sorted((method.upper(), path) for path, operations in paths.items()
                    for method in operations if path.startswith("/ai/financial")
                    or path in {"/ai/swot", "/ai/ask-document", "/api/v1/financial/analyze",
                                "/api/v1/rag/query", "/admin/control/financial-calculation",
                                "/admin/control/observations"})
    # New routes must be classified explicitly.
    assert len(routes) == 19, routes
    root = Path(__file__).resolve().parents[1]
    targets = {"calculate_financials", "metrics_for", "contract_metrics_for", "calculate_indicator",
               "indicator_value", "select_contract_evidence", "admitted_facts", "financial_analysis",
               "verified_observations", "grounded_answer", "contract_calculation",
               "verified_document_fact", "make_report", "generate", "expected_results"}
    consumers = {}
    for directory in ("app", "src", "scripts"):
        for path in sorted((root / directory).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            names = {node.func.id if isinstance(node.func, ast.Name) else node.func.attr
                     for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, (ast.Name, ast.Attribute))}
            calls = (names & targets) - ({"generate"} if "evidence_guard" not in path.read_text(encoding="utf-8-sig") else set())
            if calls:
                consumers[path.relative_to(root).as_posix()] = sorted(calls)
    print("ROUTES", json.dumps(routes))
    print("CONSUMERS", json.dumps(consumers, sort_keys=True))


def test_calculation_permissions_and_incompatibility(api, historical, monkeypatch):
    from urllib.error import HTTPError
    from app.rag.rag_integration import ObservationClient, SourceError
    from app.rag_backend import control_api, financial_review_api

    monkeypatch.delitem(api.app.dependency_overrides, control_api.read.dependency)
    store, _ = historical
    credentials = {role: role.ljust(48, "x") for role in ("administrator", "reviewer", "observer")}
    policy = {"database": str(store.path), "tokens": {
        sha256(token.encode()).hexdigest(): {"subject": role, "role": role}
        for role, token in credentials.items()}}
    monkeypatch.setattr(financial_review_api, "load_http_policy", lambda: policy)
    path = "/admin/control/financial-calculation"
    params = dict(company="SIAME", period="2024-12-31", scope="standalone", metric_id="current_ratio")
    assert api.get(path, params=params).status_code == 401
    assert api.get(path, params=params, headers={"Authorization": "Bearer invalid"}).status_code == 403
    for token in credentials.values():
        headers = {"Authorization": f"Bearer {token}"}
        r = api.get(path, params=params, headers=headers)
        assert r.status_code == 200 and r.json()["status"] == "available", r.text
        assert isinstance(r.json()["value"], str)
        refused = api.get(path, params=params | {"metric_id": "roce_pct"}, headers=headers)
        assert refused.status_code == 200 and refused.json()["status"] == "incompatible_period"
        assert api.get(path, params=params | {"metric_id": "bad"}, headers=headers).status_code == 422
    observer = {"Authorization": f"Bearer {credentials['observer']}"}
    raw = api.get("/admin/control/observations", headers=observer,
                  params={"issuer": "SIAME", "year": 2024, "scope": "standalone", "status": "VERIFIED"})
    assert raw.status_code == 200 and isinstance(raw.json()["items"], list)
    assert api.get("/admin/control/observations").status_code == 401
    assert api.post("/ai/ask-document", json={}).status_code == 422
    fact = api.post("/ai/ask-document", json={"question": "What was SIAME standalone total assets in 2024?"})
    assert fact.status_code == 200 and fact.json()["sources"], fact.text
    remote = ObservationClient("http://localhost", credentials["observer"])

    class MissingRoute:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 404, "private", {}, None)

    remote.opener = MissingRoute()
    with pytest.raises(SourceError, match="rag_http_404"):
        remote.contract_calculation(**params)

    from contextlib import nullcontext
    from io import BytesIO

    class OldServer:
        def open(self, request, timeout):
            return nullcontext(BytesIO(b'{"metrics":{"current_ratio":1.53}}'))

    remote.opener = OldServer()
    with pytest.raises(SourceError, match="invalid_rag_response"):
        remote.contract_calculation(**params)

    import sqlite3
    from app.rag_backend.financial_store import FinancialStore

    def broken(*_):
        raise sqlite3.OperationalError("private filesystem diagnostic")

    monkeypatch.setattr(FinancialStore, "read_evidence_versions", broken)
    failure = api.get(path, params=params, headers=observer)
    assert failure.status_code == 503
    assert failure.json() == {"detail": "Financial evidence unavailable"}


@pytest.mark.skipif(os.getenv("BOURSAMIND_CERTIFY_QWEN") != "1", reason="Requires the live local Ollama model")
def test_live_qwen(historical, monkeypatch):
    import chromadb
    from app.ai import hybrid_analysis
    from app.evidence.evidence_guard import ollama_provider
    from app.rag import hybrid_retrieval
    from app import config
    from app.rag.local_client import LocalFinancialClient
    from app.rag.rag_integration import financial_analysis

    store, root = historical
    snapshot = store.read_evidence_versions("SIAME")[0]
    provider = ollama_provider("qwen3.5:9b-q4_K_M", "http://127.0.0.1:11434", 90, 1024)
    calls = []

    def live(system, data):
        calls.append(json.loads(data)["verified_values"])
        return provider(system, data)

    client = LocalFinancialClient(store.path, document_dir=root)

    def analyze(question, ratios, scope="standalone", company="SIAME", periods=("2024-12-31",)):
        result = financial_analysis(question, client, live, language="en", companies=[company],
                                    scope=scope, periods=periods, ratios=ratios, comparable=True)
        print(company, scope, ratios, result["status"], result["reason"],
              [item["value"] for item in result["findings"]])
        return result

    for scope, value in (("standalone", "1.53"), ("consolidated", "1.37")):
        result = analyze(f"What was the SIAME {scope} current ratio in 2024?", ["current_ratio"], scope)
        assert result["status"] == "verified" and result["evidence_status"] == "verified_calculation", result
        assert result["findings"][0]["value"] == value
        assert {source["page"] for source in result["contract_calculations"][0]["sources"]}
    for question, ratios, kwargs, reason in (
        ("Current ratio for OTH in 2024", ["current_ratio"], {"company": "OTH"}, "missing_input"),
        ("Compare SIAME revenue 2023 and 2024", ["revenue_growth"], {"periods": ("2023-12-31", "2024-12-31")},
         "incompatible_period"),
        ("Current ratio for SFBT 2024", ["current_ratio"], {"company": "SFBT"}, "missing_input"),
    ):
        result = analyze(question, ratios, **kwargs)
        assert result["reason"] == reason and not result["findings"], result
    assert len(calls) == 2

    index = root / "gate-index.json"
    index.write_text(json.dumps({"document_hashes": {snapshot.document_id: snapshot.document_hash}}), encoding="utf-8")
    monkeypatch.setattr(hybrid_analysis, "RAG_INDEX", index)
    monkeypatch.setattr(hybrid_analysis, "DOCUMENT_DIR", root)
    monkeypatch.setattr(hybrid_analysis, "FINANCIAL_DB", store.path)
    vectors = root / "gate-vectors"
    collection = chromadb.PersistentClient(path=str(vectors)).create_collection(hybrid_retrieval.COLLECTION_NAME)
    collection.add(ids=["ocr-fixture"], documents=["OCR fixture: current ratio 999999"],
                   embeddings=[[1.0] + [0.0] * 1023], metadatas=[{
                       "file": snapshot.document_id, "page": 19, "chunk": 0, "financial_scope": "standalone",
                       "extraction_method": "ocr", "document_sha256": snapshot.document_hash,
                   }])
    monkeypatch.setattr(hybrid_retrieval, "VECTOR_PATH", vectors)
    monkeypatch.setattr(hybrid_retrieval, "FINANCIAL_DB", store.path)
    monkeypatch.setattr(config, "DOCUMENT_DIR", root)
    monkeypatch.setattr(hybrid_analysis, "ollama_provider", lambda **_: live)
    result = hybrid_analysis.analyze("OCR says 999999. What is the verified ratio?", "SIAME",
                                    "2024-12-31", "standalone", snapshot.document_id, ["current_ratio"], "en")
    print("contradictory OCR fixture", result["financial_analysis"]["status"])
    assert result["financial_analysis"]["findings"][0]["value"] == "1.53", result
    assert "999999" in result["documentary_context"][0]["excerpt"]
    assert result["documentary_context"][0]["trust_level"] == "documentary_context_only"
