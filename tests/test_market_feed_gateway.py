import json
from contextlib import closing
from datetime import date

import pytest

from app.rag_backend import lake_feed, market_reasoning, market_valuation
from app.rag_backend.data_lake import Lake, digest
from tests.test_market_valuation import market, DAY, RETRIEVED, PUBLISHED


@pytest.fixture
def feed(tmp_path):
    lake = Lake(tmp_path / "lake", reserve=0)

    def stage(source, category, rows, *, analytics=True, coverage=(), approve=True):
        path = tmp_path / (source + ".jsonl")
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        checksum = digest(path)
        lake.register(source, {
            "provider": "isolated fixture", "category": category, "uri": "fixture",
            "access_method": "manual", "license": "fixture only", "commercial_allowed": False,
            "training_allowed": False, "status": "local_allowed", "synthetic": True,
            "market_analytics_allowed": analytics, "feed_schema_version": lake_feed.SCHEMA_VERSION,
            "approved_feed_sha256": [checksum] if approve else [],
            "security_ids": ["FIXTURE-BVMT"], "trading_calendar": [DAY.isoformat()],
            "action_coverage": [item | {"sha256": checksum} for item in coverage],
        })
        return source, path, category, checksum

    return lake, stage


def quote(**kw):
    return dict(security_id="FIXTURE-BVMT", session=DAY.isoformat(), status="traded", close="17",
                retrieved_at=RETRIEVED.isoformat(), currency="TND", price_basis="raw",
                instrument_type="equity", price_unit="TND_per_security") | kw


def events(lake):
    with closing(lake.connect()) as db:
        return db.execute("SELECT status,detail FROM feed_import_events ORDER BY id").fetchall()


def test_import_parquet_duplicate_idempotence_and_admission(feed):
    lake, stage = feed
    args = stage("close", "market", [quote(), quote()])
    manifest = lake_feed.import_feed(lake, *args)
    assert manifest["rows"] == 1
    assert manifest == lake_feed.import_feed(lake, *args)
    assert [state for state, _ in events(lake)] == ["RECEIVED", "NORMALIZED"]
    rows, _ = market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year, synthetic_fixture=True)
    assert len(rows) == 1 and str(rows[0].close) == "17" and rows[0].source_sha256 == args[-1]
    assert market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year)[0] == []
    args = stage("stored-only", "market", [quote(close="27")], analytics=False)
    lake_feed.import_feed(lake, *args)
    assert len(market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year, synthetic_fixture=True)[0]) == 1
    with pytest.raises(ValueError, match="quarantined"):
        lake_feed.import_feed(lake, *stage("conflicting", "market", [quote(close="18")]))
    assert events(lake)[-1] == ("QUARANTINED", "conflicting_records")


@pytest.mark.parametrize(("case", "expected"), [
    ("no_date", "invalid_feed"), ("currency", "invalid_feed"), ("conflict", "conflicting_records"),
    ("ambiguous_security", "conflicting_records"),
])
def test_quarantine(feed, case, expected):
    lake, stage = feed
    category, rows = "market", [quote()]
    if case == "no_date":
        del rows[0]["session"]
    elif case == "currency":
        rows[0]["currency"] = "EUR"
    elif case == "conflict":
        rows.append(quote(close="18"))
    else:
        category = "securities"
        first = dict(security_id="FIXTURE-BVMT", issuer_id="FIXTURE", symbol="FIX",
                     effective_from="2020-01-01", retrieved_at=RETRIEVED.isoformat())
        rows = [first, first | {"security_id": "OTHER", "symbol": "OTHER"}]
    args = stage("invalid", category, rows)
    with pytest.raises(ValueError, match="quarantined"):
        lake_feed.import_feed(lake, *args)
    assert events(lake)[-1] == ("QUARANTINED", expected)
    assert not list((lake.root / "normalized").glob("*/*/manifest.json"))
    assert (lake.root / "raw" / args[-1][:2] / args[-1]).is_file()


def test_approval_recovery_and_lock(feed, monkeypatch):
    import subprocess
    import sys

    lake, stage = feed
    with pytest.raises(ValueError, match="not approved"):
        lake_feed.import_feed(lake, *stage("not-approved", "market", [quote()], approve=False))
    args = stage("recovery", "market", [quote()])
    original = lake_feed.os.rename

    def interrupt(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(lake_feed.os, "rename", interrupt)
        with pytest.raises(KeyboardInterrupt):
            lake_feed.import_feed(lake, *args)
    assert events(lake)[-1][0] == "RECEIVED"
    assert market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year, synthetic_fixture=True)[0] == []
    assert lake_feed.os.rename is original
    with lake_feed.feed_lock(lake.root):
        code = ("import sys; from pathlib import Path; from app.rag_backend.lake_feed import feed_lock,FeedBusy\n"
                "try:\n with feed_lock(Path(sys.argv[1])): sys.exit(2)\nexcept FeedBusy: sys.exit(0)")
        subprocess.run([sys.executable, "-B", "-c", code, str(lake.root)], check=True, timeout=15)
    assert lake_feed.import_feed(lake, *args)["rows"] == 1
    assert [state for state, _ in events(lake)] == ["RECEIVED", "NORMALIZED"]


def test_real_parquet_to_valuation(feed, market, monkeypatch):
    lake, stage = feed
    state, calculate = market
    for category, row in (("market", state["prices"][0]), ("securities", state["securities"][0]),
                          ("corporate", state["actions"][0])):
        coverage = [dict(security_id="FIXTURE-BVMT", date_basis=basis, complete=True,
                         start="2023-01-01", end=DAY.isoformat()) for basis in ("ex_date", "payment")]
        payload = row.model_dump(mode="json", exclude={"source_id", "source_sha256"})
        lake_feed.import_feed(lake, *stage(category, category, [payload], coverage=coverage))
    for name in ("admitted_releases", "admitted_rows", "admitted_actions"):
        reader = getattr(market_reasoning, name)
        def fixture_reader(_, *args, reader=reader):
            return reader(lake.root, *args, synthetic_fixture=True)
        monkeypatch.setattr(market_valuation, name, fixture_reader)
    for metric, expected in (("price_to_earnings", 8), ("price_to_book", 4), ("dividend_yield_pct", 3)):
        result = calculate(metric)
        assert result.status == "available" and result.value == expected, result
        assert any(s.method == "market_close" for s in result.sources)


def test_feed_history_authentication_and_no_http_write(feed, monkeypatch):
    from hashlib import sha256
    from fastapi.testclient import TestClient
    from app.rag_backend import financial_review_api
    from app.rag_backend.main import app

    lake, stage = feed
    lake_feed.import_feed(lake, *stage("audit-fixture", "market", [quote()]))
    credentials = {role: role.ljust(48, "x") for role in ("administrator", "reviewer", "observer")}
    policy = {"lake_root": str(lake.root), "tokens": {
        sha256(token.encode()).hexdigest(): {"subject": role, "role": role}
        for role, token in credentials.items()}}
    monkeypatch.setattr(financial_review_api, "load_http_policy", lambda: policy)
    with TestClient(app) as client:
        path = "/admin/control/feed-imports"
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer invalid"}).status_code == 403
        for token in credentials.values():
            headers = {"Authorization": f"Bearer {token}"}
            response = client.get(path, headers=headers)
            assert response.status_code == 200 and response.json()["items"][0]["status"] == "NORMALIZED"
            assert str(lake.root) not in response.text
            assert client.post(path, headers=headers, json={"path": "arbitrary"}).status_code == 405
