import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from time import perf_counter
import tracemalloc

import pytest

from tests.test_financial_contract_evidence import historical
from tests.test_financial_final_api import api
from tests.test_financial_contract import END, operand


@pytest.mark.parametrize("service", ["chroma", "ollama", "both"])
def test_hybrid_degradation_preserves_admitted_calculation(historical, monkeypatch, service):
    from app.ai import hybrid_analysis
    from chromadb.errors import NotFoundError

    store, root = historical
    document, = store.read_evidence_versions("SIAME")
    index = root / "readiness-index.json"
    index.write_text(json.dumps({"document_hashes": {document.document_id: document.document_hash}}),
                     encoding="utf8")
    monkeypatch.setattr(hybrid_analysis, "RAG_INDEX", index)
    monkeypatch.setattr(hybrid_analysis, "DOCUMENT_DIR", root)
    monkeypatch.setattr(hybrid_analysis, "FINANCIAL_DB", store.path)

    def unavailable_collection(**_):
        if service in {"chroma", "both"}:
            raise NotFoundError("private vector diagnostic")
        return {"documentary_context": []}

    def provider(_, payload):
        if service in {"ollama", "both"}:
            raise TimeoutError("private model diagnostic")
        return json.dumps({"results": json.loads(payload)["verified_values"]})

    monkeypatch.setattr(hybrid_analysis, "retrieve", unavailable_collection)
    monkeypatch.setattr(hybrid_analysis, "ollama_provider", lambda **_: provider)
    result = hybrid_analysis.analyze("Current ratio", "SIAME", "2024-12-31", "standalone",
                                     document.document_id, ["current_ratio"], "en")
    assert result["financial_analysis"]["findings"][0]["value"] == "1.53"
    assert result["financial_analysis"]["evidence_status"] == "verified_calculation"
    assert ("documentary_context_status" in result) == (service in {"chroma", "both"})
    assert ("model_status" in result) == (service in {"ollama", "both"})
    assert "private" not in json.dumps(result)


def test_concurrent_read_only_contract_and_payload(historical):
    from hashlib import file_digest
    from app.rag_backend.financial_metrics import contract_metrics_for
    from app.rag_backend.financial_models import ReportRequest

    store, root = historical
    request = ReportRequest(company="SIAME", scope="standalone", period=date(2024, 12, 31))

    def fingerprint():
        with store.path.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()

    def measure():
        start = perf_counter()
        metrics, _, calculations = contract_metrics_for(store, root, request)
        payload = json.dumps([item.model_dump(mode="json") for item in calculations])
        return perf_counter() - start, len(payload.encode()), {item.name: item.value for item in metrics}

    before = fingerprint()
    warm_time, payload_bytes, expected = measure()
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=4) as executor:
        timings = list(executor.map(lambda _: measure(), range(8)))
    wall_time = perf_counter() - start
    tracemalloc.start()
    try:
        measure()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert expected["current_ratio"] == Decimal("1.53")
    assert all(values == expected and size == payload_bytes for _, size, values in timings)
    assert fingerprint() == before
    print(f"READY benchmark report={warm_time:.3f}s payload={payload_bytes}B "
          f"8_calls_4_workers={wall_time:.3f}s max_call={max(t[0] for t in timings):.3f}s "
          f"python_peak={peak}B")


@pytest.mark.parametrize(("metric", "inputs", "expected"), [
    ("quick_ratio", {"quick_assets": "12", "current_liabilities": "8"}, "1.5"),
    ("cash_ratio", {"cash_and_cash_equivalents": "2", "current_liabilities": "8"}, ".25"),
    ("working_capital", {"current_assets": "12", "current_liabilities": "8"}, "4"),
    ("debt_to_assets", {"financial_debt": "6", "assets": "12"}, ".5"),
    ("net_debt_to_ebitda", {"financial_debt": "6", "cash_and_cash_equivalents": "2", "ebitda": "8"}, ".5"),
    ("operating_cash_flow", {"operating_cash_flow": "8"}, "8"),
    ("operating_cash_flow_margin_pct", {"operating_cash_flow": "8", "revenue": "16"}, "50"),
    ("free_cash_flow", {"operating_cash_flow": "8", "capital_expenditure": "3"}, "5"),
    ("net_profit_growth_pct", {"net_income": "12", "net_income_prior": "8"}, "50"),
])
def test_additional_versioned_indicator_fixtures(metric, inputs, expected):
    from app.rag_backend.financial_models import calculate_indicator

    rows = []
    for name, value in inputs.items():
        year = 2023 if name.endswith("_prior") else 2024
        rows.append(operand(name, value, fiscal_year=year, period_start=date(year, 1, 1),
                            period_end=date(year, 12, 31)))
    result = calculate_indicator(metric, rows, period=END, scope="standalone")
    assert result.status == "available" and result.formula_version == 1
    assert result.value == Decimal(expected)


def test_api_payload_limits_and_pagination(api):
    headers = {"Authorization": "Bearer fixture"}
    response = api.post("/api/v1/rag/query", json={"question": "x" * 17000}, headers=headers)
    assert response.status_code == 413 and response.json()["error"] == "Request exceeds 16 KiB"
    listing = api.get("/ai/financial/documents", params={"offset": 0, "limit": 1})
    second = api.get("/ai/financial/documents", params={"offset": 1, "limit": 1})
    assert listing.status_code == second.status_code == 200
    assert len(listing.json()["documents"]) == len(second.json()["documents"]) == 1
    assert listing.json()["documents"] != second.json()["documents"]
    assert api.get("/ai/financial/documents", params={"limit": 1000}).status_code == 422


def test_administration_permissions_and_session(historical, monkeypatch):
    from hashlib import sha256
    from fastapi.testclient import TestClient
    from app.ingestion import ingestion_admin_api
    from app.ingestion.ingestion_catalog import IngestionCatalog
    from app.rag_backend import control_session, financial_review_api
    from app.rag_backend.data_lake import Lake
    from app.rag_backend.main import app

    store, root = historical
    lake = Lake(root / "readiness-lake")
    lake.connect().close()
    catalog = IngestionCatalog(root / "readiness-ingestion.sqlite")
    catalog.initialize()
    monkeypatch.setattr(ingestion_admin_api, "CATALOG_PATH", catalog.database)
    credentials = {role: role.ljust(48, "x") for role in ("administrator", "observer")}
    policy = {"database": str(store.path), "lake_root": str(lake.root), "tokens": {
        sha256(token.encode()).hexdigest(): {"subject": role, "role": role}
        for role, token in credentials.items()}}
    monkeypatch.setattr(financial_review_api, "load_http_policy", lambda: policy)
    monkeypatch.setattr(control_session, "load_http_policy", lambda: policy)
    monkeypatch.setattr(control_session, "sessions", {})
    monkeypatch.setattr(control_session, "attempts", control_session.deque())
    admin = {"Authorization": "Bearer " + credentials["administrator"]}
    observer = {"Authorization": "Bearer " + credentials["observer"]}
    with TestClient(app, base_url="https://localhost:8001") as client:
        assert client.get("/health").status_code == 200
        assert client.post("/ai/chat", json={}).status_code == 422
        for suffix in ("models", "environment", "coverage", "imports", "sources"):
            path = "/admin/control/" + suffix
            assert client.get(path).status_code == 401
            assert client.get(path, headers=observer).status_code == 200
        assert client.get("/admin/control/audit", headers=observer).status_code == 403
        assert client.get("/admin/control/audit", headers=admin).status_code == 200
        assert client.get("/admin/control/evaluation/unknown", headers=observer).status_code == 404
        assert client.get("/admin/control/page/unknown/unknown", params={"page": 0}, headers=observer).status_code == 422
        for suffix in ("documents", "errors"):
            path = "/admin/ingestion/" + suffix
            assert client.get(path, headers=observer).status_code == 403
            assert client.get(path, headers=admin).status_code == 200
        assert client.get("/admin/ingestion/documents/" + ("0" * 64) + "/events", headers=admin).status_code == 404
        assert client.get("/admin/session").status_code == 401
        csrf = {"Origin": control_session.ORIGIN, "X-Control-CSRF": "1"}
        assert client.post("/admin/session/login", json={"token": credentials["administrator"]},
                           headers=csrf).status_code == 204
        assert client.get("/admin/session").json()["role"] == "administrator"
        assert client.post("/admin/session/logout").status_code == 403
        assert client.post("/admin/session/logout", headers=csrf).status_code == 204
        assert client.get("/admin/session").status_code == 401
