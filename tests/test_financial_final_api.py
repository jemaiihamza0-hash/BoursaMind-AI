import json
from contextlib import nullcontext
from datetime import date
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from tests.test_financial_contract_evidence import historical

REPORT = {"company": "SIAME", "period": "2024-12-31", "scope": "standalone"}
MANUAL = dict(company="fixture", revenue_current=120, revenue_previous=100, net_profit=12,
              equity=60, debt=30, total_assets=100)


def echo(_, data):
    return json.dumps({"results": json.loads(data)["verified_values"]})


@pytest.fixture
def api(historical, monkeypatch):
    from app.rag_backend import client_gateway, control_api, financial_api, rag
    from app.rag_backend.main import app

    source, root = historical
    monkeypatch.setattr(financial_api, "store", source)
    monkeypatch.setattr(financial_api, "DOCUMENT_DIR", root)
    monkeypatch.setattr(rag, "DOC_DIR", root)
    monkeypatch.setattr(financial_api.LearningStore, "record_response", lambda *_: None)
    monkeypatch.setattr(client_gateway, "admit", lambda *_: ("fixture", None, None))
    monkeypatch.setattr(client_gateway, "finish", lambda *_: None)
    monkeypatch.setenv("BOURSAMIND_CLIENT_RAG_SHA256", source.read_evidence_versions("SIAME")[0].document_hash)
    # Control auth uses the production dependency, with a fixture identity.
    auth = control_api.read.dependency
    monkeypatch.setitem(app.dependency_overrides, auth, lambda: ({"database": str(source.path)}, None))
    monkeypatch.setattr(control_api, "_database", lambda _: source.path)
    return TestClient(app)


def test_api_read_routes_and_legacy_validation(api):
    for path, keys in (
        ("/ai/financial/statements/SIAME", {"company", "observations", "document_hash"}),
        ("/ai/financial/documents", {"documents"}),
        ("/ai/financial/diagnostics/SIAME", {"counts", "review", "check_outcomes", "page_warnings"}),
        ("/ai/financial/compare?left=SIAME&right=SFBT&period=2024-12-31&scope=standalone",
         {"period", "scope", "metrics", "ratios"}),
    ):
        response = api.get(path)
        assert response.status_code == 200, response.text
        assert keys <= response.json().keys(), response.text
    for path in ("report", "swot", "validate", "lookup"):
        payload = REPORT if path != "validate" else {"company": "SIAME"}
        response = api.post(f"/ai/financial/{path}", json=payload)
        assert response.status_code == 200, response.text
        if path == "lookup":
            assert all(row["status"] == "VERIFIED" and isinstance(row["value"], str) for row in response.json())
    for path in ("extract", "validate", "report", "swot", "reason", "lookup", "feedback", "validation-revisions"):
        assert api.post(f"/ai/financial/{path}", json={}).status_code == 422
    assert api.get("/ai/financial/statements/NONEXISTENT").status_code == 404
    result = api.post("/ai/financial/reason", json={"question": "What was SIAME standalone current ratio in 2024?"})
    assert result.status_code == 200 and "plan" in result.json()


def test_write_capable_routes_against_copy(api, historical):
    store, _ = historical
    document = store.read_evidence_versions("SIAME")[0]
    body = {"company": document.company, "company_name": document.company_name,
            "document_id": document.document_id}
    extract = api.post("/ai/financial/extract", json=body)
    assert extract.status_code == 200 and extract.json()["duplicate"] is True
    wrong = api.post("/ai/financial/extract", json=body | {"company": "FIXTURE"})
    assert wrong.status_code == 409
    revision = api.post("/ai/financial/validation-revisions", json={"company": "SIAME"})
    assert revision.status_code == 200, revision.text
    feedback = api.post("/ai/financial/feedback", json={"response_id": "0" * 32, "category": "helpful"})
    assert feedback.status_code == 404


def test_client_gateway_and_remote_calculation(api, monkeypatch):
    from app.rag.rag_integration import ObservationClient, financial_analysis
    from app.rag_backend import semantic_evidence

    auth = {"Authorization": "Bearer fixture"}
    assert api.post("/api/v1/financial/analyze", json=MANUAL).status_code == 401
    result = api.post("/api/v1/financial/analyze", json=MANUAL, headers=auth)
    assert result.status_code == 200 and result.json()["evidence_status"] == "unverified_client_inputs"
    assert result.json()["result"]["metrics"]["roe_pct"] == 20
    assert api.post("/api/v1/financial/analyze", json={}, headers=auth).status_code == 422

    async def select_only_first(_, rows):
        return ([0] if rows else []), "fixture"

    monkeypatch.setattr(semantic_evidence, "synthesize", select_only_first)
    answer = api.post("/api/v1/rag/query", headers=auth,
                      json={"question": "What was SIAME standalone current ratio in 2024?"})
    assert answer.status_code == 200 and answer.json()["result"]["sources"]
    assert api.post("/api/v1/rag/query", json={}, headers=auth).status_code == 422
    remote = ObservationClient("http://localhost", "fixture")

    class Opener:
        def open(self, request, timeout):
            response = api.get(request.full_url, headers=auth)
            assert response.status_code == 200, response.text
            return nullcontext(BytesIO(response.content))

    remote.opener = Opener()
    report = financial_analysis("Calculate", remote, echo, language="en", companies=["SIAME"],
                                scope="standalone", periods=[REPORT["period"]], ratios=["current_ratio"])
    assert report["status"] == "verified", report
    assert report["evidence_status"] == "verified_calculation"
    assert report["findings"][0]["value"] == "1.53"


@pytest.mark.parametrize("package", ["app", "src"])
def test_guard_hallucinations_and_admission(historical, package):
    from app.rag.local_client import LocalFinancialClient
    from app.rag import rag_integration
    from boursamind_ai import rag_integration as packaged

    integration = rag_integration if package == "app" else packaged
    source, root = historical
    client = LocalFinancialClient(source.path, document_dir=root)

    def apply(provider, ratio="current_ratio", scope="standalone"):
        return integration.financial_analysis("Calculate", client, provider, language="en",
            companies=["SIAME"], scope=scope, periods=[REPORT["period"]], ratios=[ratio])

    assert apply(echo)["findings"][0]["value"] == "1.53"
    for field, value, reason in (("value", "999999", "unsupported_value_or_unit"),
                                 ("refs", ["invented"], "unsupported_reference_or_unit")):
        def hallucinate(_, payload):
            rows = json.loads(payload)["verified_values"]
            rows[0][field] = value
            return json.dumps({"results": rows})
        rejected = apply(hallucinate)
        assert (rejected["status"], rejected["reason"], rejected["findings"]) == ("rejected", reason, [])
    assert apply(echo, "net_profit_margin")["reason"] == "incompatible_period"


def test_detached_guard_package_is_declarative():
    from app.evidence.evidence_guard import generate
    from boursamind_ai.evidence_guard import generate as packaged

    package = {"language": "en", "evidence": [
        {"id": "a", "source": "user", "entity": "SIAME", "scope": "standalone",
         "period": "2024-12-31", "metric": "assets", "value": "100.01", "unit": "TND"},
    ], "checks": [{"operation": "fact", "refs": ["a"]}]}
    for runner in (generate, packaged):
        response = runner("Calculate", package, echo)
        assert response["evidence_status"] == "unverified_client_inputs"


def test_conflict_blocks_report_semantic_and_local(api, historical, monkeypatch):
    from app.rag.local_client import LocalFinancialClient
    from app.rag.rag_integration import financial_analysis
    from app.rag_backend import semantic_evidence
    from app.rag_backend.financial_store import FinancialStore

    store, root = historical
    snapshot = store.read_evidence_versions("SIAME")[0]
    conflict = snapshot.model_copy(update={"document_hash": "f" * 64})
    original = FinancialStore.read_evidence_versions
    monkeypatch.setattr(FinancialStore, "read_evidence_versions",
                        lambda self, company: [snapshot, conflict] if company == "SIAME" else original(self, company))
    response = api.post("/ai/financial/report", json=REPORT)
    assert response.status_code == 200
    current = next(row for row in response.json()["contract_calculations"] if row["metric_id"] == "current_ratio")
    assert current["status"] == "conflicting_sources" and current["value"] is None
    rows, _ = semantic_evidence.evidence_for("What was SIAME standalone current ratio in 2024?", store.path)
    assert rows == []
    local = financial_analysis("Calculate", LocalFinancialClient(store.path, document_dir=root),
                               echo, language="en", companies=["SIAME"], scope="standalone",
                               periods=[REPORT["period"]], ratios=["current_ratio"])
    assert local["reason"] == "conflicting_sources" and not local["findings"]


def test_semantic_and_hybrid_ocr_context(historical, monkeypatch):
    from app.ai import hybrid_analysis
    from app.rag_backend import rag, semantic_evidence
    from app.rag_backend.financial_contract_evidence import admitted_facts

    store, root = historical
    snapshot = store.read_evidence_versions("SIAME")[0]
    filename = snapshot.document_id
    index = root / "fixture-index.json"
    index.write_text(json.dumps({"document_hashes": {filename: snapshot.document_hash}}), encoding="utf8")
    monkeypatch.setattr(hybrid_analysis, "RAG_INDEX", index)
    monkeypatch.setattr(hybrid_analysis, "DOCUMENT_DIR", root)
    monkeypatch.setattr(hybrid_analysis, "FINANCIAL_DB", store.path)
    monkeypatch.setattr(rag, "DOC_DIR", root)
    monkeypatch.setattr(hybrid_analysis, "retrieve", lambda **_: {"documentary_context": [
        {"document": filename, "page": 19, "chunk": 0, "document_sha256": snapshot.document_hash,
         "distance": 0.01, "text": "OCR: current ratio 999999"},
    ]})
    monkeypatch.setattr(hybrid_analysis, "ollama_provider", lambda **_: echo)
    answer = hybrid_analysis.analyze("Calculate", "SIAME", REPORT["period"], "standalone",
                                     filename, ["current_ratio"], "en")
    assert answer["financial_analysis"]["findings"][0]["value"] == "1.53"
    assert answer["documentary_context"][0]["trust_level"] == "documentary_context_only"
    rows, _ = semantic_evidence.evidence_for("What was SIAME standalone current ratio in 2024?", store.path)
    assert rows and rows[0].sources
    assert semantic_evidence.verify('{"claims":[{"id":0,"value":"999999"}]}', rows)[0] == []
    assert semantic_evidence.verify('{"claims":[{"id":9,"value":"1.53"}]}', rows)[0] == []
    assert not admitted_facts(store, root, company="SFBT", period=date(2024, 12, 31), scope="consolidated")
