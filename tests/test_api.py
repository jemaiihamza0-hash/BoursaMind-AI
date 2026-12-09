"""API security, permissions, quotas, sessions and the v1 wire contract."""
import json
import logging
import sqlite3
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api import keys, security
from app.api.main import create_app
from app import services
from tests.fixtures.platform_v1_schemas import FinancialResponse, RagResponse

ANALYZE = {"company": "Société X", "revenue_current": 120, "revenue_previous": 100, "net_profit": 12,
           "equity": 60, "debt": 30, "total_assets": 200, "total_liabilities": 140}


class FakeCorpus:
    def __init__(self):
        self.answer_value = {"status": "insufficient_context", "answer": None, "citations": []}

    async def answer(self, question, limit=6, issuers=None, years=None):
        return self.answer_value

    def search(self, question, limit=5, issuers=None, years=None, prose=False):
        return [{"text": "extrait", "issuer": "BIAT", "source": "https://x.tn/a.pdf", "page": 1}]

    def status(self):
        return {"cursor": 1, "documents_by_status": {"published": 1}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BOURSAMIND_CLIENT_DB", str(tmp_path / "client.sqlite"))
    keys._ready.clear()
    security.failures.events.clear()
    corpus = FakeCorpus()
    monkeypatch.setattr(services, "corpus", lambda: corpus)
    monkeypatch.setattr(security, "SECURE_COOKIES", False)
    with keys.connect(write=True) as db:
        admin_client = keys.create_client(db, "test", name="ops", owner="ops", kind="admin", scopes={"admin"},
                                          rpm=60, daily=1000, concurrency=1)
        admin = keys.issue(db, "test", admin_client, {"admin"}, 1)
        platform_client = keys.create_client(db, "test", name="platform", owner="ops", kind="service",
                                             scopes={"rag:query", "financial:analyze", "status:read"},
                                             rpm=5, daily=1000, concurrency=1)
        platform = keys.issue(db, "test", platform_client, {"rag:query", "financial:analyze", "status:read"}, 1)
    app = create_app()
    local = TestClient(app, client=("127.0.0.1", 5000))
    outside = TestClient(app, base_url="https://testserver", client=("198.51.100.7", 5000))
    return {"app": app, "local": local, "outside": outside, "corpus": corpus, "admin": admin,
            "platform": platform, "platform_client": platform_client, "admin_client": admin_client}


def bearer(issued):
    return {"Authorization": "Bearer " + issued["token"]}


def test_missing_malformed_and_unknown_credentials_are_refused(env):
    client = env["local"]
    response = client.post("/api/v1/financial/analyze", json=ANALYZE)
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    assert response.json()["quota_consumed"] is False
    assert client.post("/api/v1/financial/analyze", json=ANALYZE,
                       headers={"X-API-Key": env["platform"]["token"]}).json()["error"].startswith("Use Authorization")
    forged = "bm9_" + "0" * 32 + "." + "A" * 43
    assert client.post("/api/v1/financial/analyze", json=ANALYZE,
                       headers={"Authorization": "Bearer " + forged}).status_code == 401
    assert client.post("/api/v1/financial/analyze", json=ANALYZE,
                       headers={"Authorization": "Bearer not-a-key"}).status_code == 401


def test_scopes_and_roles_are_isolated(env):
    client = env["local"]
    assert client.get("/api/v1/financials/coverage", headers=bearer(env["platform"])).status_code == 403
    assert client.get("/admin/overview", headers=bearer(env["platform"])).status_code == 403
    # An admin key administers; it does not read data.
    assert client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["admin"])).status_code == 403
    with keys.connect(write=True) as db, pytest.raises(ValueError):
        keys.create_client(db, "test", name="x", owner="x", kind="external", scopes={"admin"},
                           rpm=1, daily=1, concurrency=1)
    with keys.connect(write=True) as db, pytest.raises(ValueError):
        keys.create_client(db, "test", name="x", owner="x", kind="external", scopes={"rag:query"},
                           rpm=500, daily=1, concurrency=1)  # above the external cap


def test_v1_financial_analyze_matches_the_platform_contract(env):
    response = env["local"].post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"]))
    assert response.status_code == 200
    payload = json.loads(response.content, parse_float=Decimal)
    parsed = FinancialResponse.model_validate(payload)
    assert response.headers["x-request-id"] == parsed.request_id
    assert parsed.result.metrics["roe_pct"] == Decimal("20.0") and parsed.quota_consumed is True
    assert env["local"].post("/api/v1/financial/analyze", json=ANALYZE | {"equity": 0},
                             headers=bearer(env["platform"])).status_code == 422


@pytest.mark.parametrize("answer,evidence", [
    ({"status": "insufficient_context", "answer": None, "citations": []}, "unavailable"),
    ({"status": "computed_answer", "answer": "Le PNB de la BIAT au 31/12/2024 : 1 234 MTND.",
      "missing": [], "citations": [{"issuer": "BIAT", "source": "https://x.tn/biat_2024.pdf", "document": "d",
                                    "version": "v", "page": 3, "status": "VERIFIED", "text": "PNB 1 234 567"}]},
     "ai_interpretation_of_document_excerpts"),
    ({"status": "grounded_answer", "answer": "Les commissaires aux comptes sont X et Y [0].", "model": "qwen",
      "citations": [{"issuer": "STB", "source": "https://x.tn/stb.pdf", "document": "d", "version": "v",
                     "page": 9, "title": "Rapport", "text": "Commissaires aux comptes : X et Y"}]},
     "ai_interpretation_of_document_excerpts"),
    ({"status": "documentary_context", "answer": None, "model": None,
      "citations": [{"issuer": "STB", "source": "https://x.tn/stb.pdf", "document": "d", "version": "v",
                     "page": 9, "title": "Rapport", "text": "extrait"}]},
     "ai_interpretation_of_document_excerpts"),
])
def test_v1_rag_query_uses_the_new_engine_and_matches_the_platform_contract(env, answer, evidence):
    env["corpus"].answer_value = answer
    response = env["local"].post("/api/v1/rag/query", json={"question": "PNB de la BIAT en 2024 ?"},
                                 headers=bearer(env["platform"]))
    assert response.status_code == 200
    parsed = RagResponse.model_validate(json.loads(response.content, parse_float=Decimal))
    assert parsed.evidence_status == evidence
    assert parsed.request_id == response.headers["x-request-id"]


def test_rate_limit_and_concurrency_quotas(env):
    client = env["local"]
    for _ in range(5):
        assert client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"])).status_code == 200
    refused = client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"]))
    assert refused.status_code == 429 and refused.headers["retry-after"] == "60"
    assert refused.json()["quota_consumed"] is False
    with keys.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM usage WHERE admitted=0").fetchone()[0] == 1


def test_model_concurrency_is_bounded_per_client(env):
    with keys.connect(write=True) as db:  # a model request still running for this client
        keys._admit(db, keys._key(db, env["platform"]["key_id"]), "rag:query", "api/v1/rag/query", "m",
                    int(__import__("time").time()))
    response = env["local"].post("/api/v1/rag/query", json={"question": "Q ?"}, headers=bearer(env["platform"]))
    assert response.status_code == 429 and response.json()["error"] == "Concurrent request limit reached"


def test_revocation_and_suspension_are_immediate(env):
    client = env["local"]
    assert client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"])).status_code == 200
    with keys.connect(write=True) as db:
        keys.set_client_status(db, "test", env["platform_client"], "suspended")
    assert client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"])).status_code == 401
    with keys.connect(write=True) as db:
        keys.set_client_status(db, "test", env["platform_client"], "active")
        keys.revoke_key(db, "test", env["platform"]["key_id"])
    assert client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"])).status_code == 401


def test_plain_http_is_refused_outside_internal_networks(env):
    plain = TestClient(env["app"], client=("198.51.100.7", 5000))
    assert plain.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"])).status_code == 403
    assert plain.get("/health").status_code == 200
    assert env["outside"].post("/api/v1/financial/analyze", json=ANALYZE,
                               headers=bearer(env["platform"])).status_code == 200


def test_forwarded_proto_is_trusted_only_from_configured_proxies(env, monkeypatch):
    proxy = TestClient(env["app"], client=("10.0.0.2", 5000))
    headers = bearer(env["platform"]) | {"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.7"}
    assert proxy.post("/api/v1/financial/analyze", json=ANALYZE, headers=headers).status_code == 403
    monkeypatch.setattr(security, "PROXIES", [security.ip_network("10.0.0.0/24")])
    assert proxy.post("/api/v1/financial/analyze", json=ANALYZE, headers=headers).status_code == 200
    # The admin console stays internal: the real client is outside even behind the proxy.
    assert proxy.get("/admin/overview", headers=bearer(env["admin"]) | headers).status_code == 404


def test_admin_routes_are_hidden_from_outside(env):
    assert env["outside"].get("/admin/whoami", headers=bearer(env["admin"])).status_code == 404
    assert env["outside"].get("/control/").status_code == 404
    assert env["local"].get("/admin/whoami", headers=bearer(env["admin"])).json()["client"] == "ops"


def test_request_bodies_are_bounded(env):
    response = env["local"].post("/api/v1/financial/analyze", content=b"{" + b" " * 70000 + b"}",
                                 headers=bearer(env["platform"]) | {"Content-Type": "application/json"})
    assert response.status_code == 413
    assert env["local"].post("/api/v1/rag/query", json={"question": "x" * 4001},
                             headers=bearer(env["platform"])).status_code == 422


def test_control_session_cookie_csrf_and_logout(env):
    client = env["local"]
    page = client.get("/control/control.css")
    assert page.headers["cache-control"] == "no-cache" and "default-src 'self'" in page.headers["content-security-policy"]
    login = client.post("/admin/session", json={"key": env["admin"]["token"]})
    assert login.status_code == 200
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    csrf = login.json()["csrf"]
    assert client.get("/admin/whoami").status_code == 200
    body = {"name": "partner", "owner": "x", "kind": "external", "scopes": ["search:read"],
            "rpm": 10, "daily": 100, "concurrency": 1}
    assert client.post("/admin/clients", json=body).status_code == 403  # no CSRF token
    created = client.post("/admin/clients", json=body, headers={"X-CSRF-Token": csrf})
    assert created.status_code == 201 and created.json()["key"]["token"].startswith("bm9_")
    assert client.delete("/admin/session", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/admin/whoami").status_code == 401
    # A login with a data key opens no session.
    assert client.post("/admin/session", json={"key": env["platform"]["token"]}).status_code == 403


def test_admin_cannot_lock_itself_out_and_revocation_ends_sessions(env):
    client = env["local"]
    assert client.patch(f"/admin/clients/{env['admin_client']}/status", json={"status": "revoked"},
                        headers=bearer(env["admin"])).status_code == 409
    login = client.post("/admin/session", json={"key": env["admin"]["token"]})
    assert login.status_code == 200
    with keys.connect(write=True) as db:
        keys.revoke_key(db, "test", env["admin"]["key_id"])
    assert client.get("/admin/whoami").status_code == 401


def test_repeated_authentication_failures_are_throttled(env):
    client = env["local"]
    for _ in range(security.failures.limit):
        client.post("/api/v1/financial/analyze", json=ANALYZE, headers={"Authorization": "Bearer nope"})
    response = client.post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"]))
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 0


def test_secrets_are_never_stored_nor_logged(env, caplog):
    token = env["platform"]["token"]
    with caplog.at_level(logging.INFO, logger="boursamind.access"):
        env["local"].post("/api/v1/financial/analyze", json=ANALYZE, headers=bearer(env["platform"]))
    assert caplog.records and all(token not in record.getMessage() for record in caplog.records)
    database = sqlite3.connect(keys.database_path())
    dump = "\n".join(database.iterdump())
    assert token not in dump and token.split(".")[1] not in dump
    with pytest.raises(sqlite3.DatabaseError):
        database.execute("DELETE FROM client_audit")


def test_errors_are_uniform_json(env):
    response = env["local"].get("/api/v1/unknown")
    assert response.status_code == 404 and set(response.json()) >= {"request_id", "error"}
    assert response.headers["x-content-type-options"] == "nosniff"


def test_existing_store_is_migrated_additively(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite"
    legacy = sqlite3.connect(path)
    legacy.executescript(keys.SCHEMA)
    legacy.execute("INSERT INTO clients VALUES ('c','old','','o','active','financial:analyze',10,100,1,0,0)")
    token = "bm9_" + "a" * 32 + "." + "B" * 43
    legacy.execute("INSERT INTO api_keys VALUES (?,?,?,?,?,NULL,NULL)",
                   ("a" * 32, "c", keys.verifier(token), "financial:analyze", 4102444800))
    legacy.commit()
    legacy.close()
    monkeypatch.setenv("BOURSAMIND_CLIENT_DB", str(path))
    keys._ready.clear()
    principal = keys.admit(token, "financial:analyze", "api/v1/financial/analyze")
    assert principal["kind"] == "external"
    with keys.connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == keys.VERSION


def test_published_contract_matches_the_application():
    """docs/openapi.json is the contract given to consumers (M05): regenerate it with the app."""
    from pathlib import Path

    published = json.loads((Path(__file__).parents[1] / "docs" / "openapi.json").read_text(encoding="utf-8"))
    spec = json.loads(json.dumps(create_app().openapi()))
    assert published == spec
    assert all(op["security"] for ops in spec["paths"].values() for op in ops.values())
