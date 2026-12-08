import json
from datetime import date
from hashlib import sha256

import pytest

from app.rag_backend import collector_market_adapter as adapter, lake_feed, market_reasoning
from tests.test_market_feed_gateway import feed
from tests.test_market_valuation import market

DAY = date(2025, 6, 30)


@pytest.fixture
def inputs(tmp_path):
    symbol = {"mnemo": "FIX", "issuer_id": "FIXTURE", "security_id": "FIXTURE-BVMT",
              "bvmt_code": "FIX", "currency": "TND", "instrument_type": "equity",
              "price_unit": "TND_per_security", "effective_from": "2020-01-01", "reference": "fixture identity"}
    other = symbol | {"mnemo": "ALT", "issuer_id": "ALT-FIXTURE", "security_id": "ALT-BVMT", "bvmt_code": "ALT"}
    rows = [{"seance": DAY.isoformat(), "data": [{"mnemo": "FIX", "cloture": 17},
                                                 {"mnemo": "ALT", "cloture": 22}]}]
    paths = [tmp_path / name for name in ("source.ndjson", "register.json", "authorization.json")]

    def stage(rows=rows, entries=(symbol, other), **changes):
        source, registry, auth = paths
        source.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        registry.write_text(json.dumps({"entries": entries}), encoding="utf8")
        record = {"export_id": "fixture", "source_reference": "fixture documented NDJSON",
                  "interpretation": "raw_traded_close", "retrieved_at": "2025-06-30T17:00:00+01:00",
                  "source_sha256": sha256(source.read_bytes()).hexdigest(),
                  "registry_sha256": sha256(registry.read_bytes()).hexdigest()} | changes
        auth.write_text(json.dumps(record), encoding="utf8")
        return {"authorization_sha256": sha256(auth.read_bytes()).hexdigest(), "as_of": DAY}

    return paths, stage, rows[0], symbol, other


def test_multiple_symbols_exact_identity_and_provenance(inputs, tmp_path):
    paths, stage, row, _, _ = inputs
    opts = stage([row, row])
    report, candidate = adapter.inspect_export(*paths, **opts)
    assert report["status"] == "candidate_not_approved"
    assert report["candidate_sha256"] == sha256(candidate).hexdigest()
    assert report["provenance"]["source_sha256"] == sha256(paths[0].read_bytes()).hexdigest()
    assert report["authorization_sha256"] == opts["authorization_sha256"]
    by_id = {item["record"]["security_id"]: item for item in report["records"]}
    entry = by_id["FIXTURE-BVMT"]
    assert entry["record"]["close"] == "17"
    assert [item["line"] for item in entry["origins"]] == [1, 2]
    assert by_id["ALT-BVMT"]["record"]["close"] == "22"
    assert all(name not in entry["record"] for name in
               ("published_at", "volume", "turnover", "shares_outstanding", "source_sha256"))
    output = tmp_path / "lot"
    adapter.prepare(output, report, candidate)
    adapter.verify_candidate(output, *adapter.inspect_export(*paths, **opts))
    (output / "candidate.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError, match="candidate_or_provenance_mismatch"):
        adapter.verify_candidate(output, *adapter.inspect_export(*paths, **opts))
    paths[0].write_bytes(b"changed")
    with pytest.raises(ValueError, match="source_hash_mismatch"):
        adapter.inspect_export(*paths, **opts)


@pytest.mark.parametrize(("row", "code"), [
    ({"mnemo": "fix", "cloture": 17}, "unknown_mnemo"),
    ({"mnemo": "FIX"}, "record_fields"),
    ({"mnemo": "FIX", "cloture": -1}, "invalid_close"),
    ({"mnemo": "FIX", "cloture": True}, "invalid_close"),
    ({"mnemo": "FIX", "cloture": 1, "currency": "EUR"}, "record_fields"),
    ({"mnemo": "FIX", "cloture": 1, "adjusted_close": 1}, "record_fields"),
    ({"mnemo": "FIX", "cloture": 1, "dividend": 1}, "record_fields"),
])
def test_invalid_row_quarantines_entire_lot(inputs, tmp_path, row, code):
    paths, stage, session, _, other = inputs
    opts = stage([session | {"data": [row, {"mnemo": other["mnemo"], "cloture": 22}]}])
    report, candidate = adapter.inspect_export(*paths, **opts)
    assert candidate is None and report["status"] == "quarantined"
    assert report["quarantine"][0]["code"] == code
    assert report["candidate_sha256"] is None and report["record_count"] == 1
    output = tmp_path / "quarantine"
    adapter.prepare(output, report, candidate)
    assert sorted(p.name for p in output.iterdir()) == ["report.json"]


def test_ambiguous_registry_conflicts_and_future_session(inputs):
    paths, stage, row, symbol, other = inputs
    report, _ = adapter.inspect_export(*paths, **stage([row], [symbol, other, symbol | {"issuer_id": "another"}]))
    assert report["quarantine"][0]["code"] == "ambiguous_identity"
    report, candidate = adapter.inspect_export(*paths, **stage([
        row, row | {"data": [{"mnemo": "FIX", "cloture": 18}]},
        row | {"seance": "2025-07-01"}, row | {"seance": "20250630"},
    ]))
    assert candidate is None
    assert [entry["code"] for entry in report["quarantine"]] == [
        "conflicting_session", "future_or_inconsistent_session", "invalid_session",
    ]


def test_source_authorization_and_wrong_currency(inputs):
    paths, stage, rows, symbol, other = inputs
    opts = stage(normalization_allowed=False)
    with pytest.raises(ValueError):
        adapter.inspect_export(*paths, **opts)
    opts = stage([rows], [symbol | {"currency": "EUR"}, other])
    with pytest.raises(ValueError):
        adapter.inspect_export(*paths, **opts)
    opts = stage()
    paths[1].write_text('{"entries":[]}', encoding="utf8")
    with pytest.raises(ValueError, match="registry_hash_mismatch"):
        adapter.inspect_export(*paths, **opts)


def test_candidate_goes_to_real_gateway_only_after_explicit_approval(inputs, tmp_path, feed, market, monkeypatch):
    from app.rag_backend.data_lake import digest
    from contextlib import closing

    paths, stage, session, _, _ = inputs
    report, candidate = adapter.inspect_export(*paths, **stage([
        session | {"data": [{"mnemo": "FIX", "cloture": 17}]},
    ]))
    output = tmp_path / "lot"
    adapter.prepare(output, report, candidate)
    lake, stage_feed = feed
    source, _, category, _ = stage_feed("approval-fixture", "market", [], approve=False)
    normalized = output / "candidate.jsonl"
    checksum = digest(normalized)
    assert checksum == report["candidate_sha256"]
    with pytest.raises(ValueError, match="not approved"):
        lake_feed.import_feed(lake, source, normalized, category, checksum)
    assert market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year, synthetic_fixture=True)[0] == []
    with closing(lake.connect()) as db, db:
        db.execute("""UPDATE sources SET metadata=json_set(metadata,'$.approved_feed_sha256',json(?))
                      WHERE id=?""", (json.dumps([checksum]), source))
    manifest = lake_feed.import_feed(lake, source, normalized, category, checksum)
    assert manifest == lake_feed.import_feed(lake, source, normalized, category, checksum)
    rows, _ = market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year, synthetic_fixture=True)
    assert len(rows) == 1 and rows[0].source_sha256 == checksum and rows[0].close == 17
    assert market_reasoning.admitted_rows(lake.root, "FIXTURE-BVMT", DAY.year)[0] == []
    state, calculate = market
    coverage = [dict(security_id="FIXTURE-BVMT", date_basis=basis, complete=True,
                     start="2023-01-01", end=DAY.isoformat()) for basis in ("ex_date", "payment")]
    for category, row in (("securities", state["securities"][0]), ("corporate", state["actions"][0])):
        payload = row.model_dump(mode="json", exclude={"source_id", "source_sha256"})
        lake_feed.import_feed(lake, *stage_feed(category, category, [payload], coverage=coverage))
    from app.rag_backend import market_valuation

    for name in ("admitted_releases", "admitted_rows", "admitted_actions"):
        reader = getattr(market_reasoning, name)
        def fixture_reader(_, *args, reader=reader):
            return reader(lake.root, *args, synthetic_fixture=True)
        monkeypatch.setattr(market_valuation, name, fixture_reader)
    for metric, expected in (("price_to_earnings", 8), ("price_to_book", 4), ("dividend_yield_pct", 3)):
        result = calculate(metric)
        assert result.status == "available" and result.value == expected
        assert any(s.method == "market_close" and s.document_hash == checksum for s in result.sources)


def test_cli_preview_prepare_verify(inputs, tmp_path, monkeypatch, capsys):
    import sys

    paths, stage, _, _, _ = inputs
    opts = stage()
    output = tmp_path / "cli-lot"
    args = [str(paths[0]), "--registry", str(paths[1]), "--authorization", str(paths[2]),
            "--authorization-sha256", opts["authorization_sha256"], "--as-of", DAY.isoformat(),
            "--output", str(output)]
    for operation in ("preview", "prepare", "verify"):
        monkeypatch.setattr(sys, "argv", ["collector_market_adapter", operation, *args])
        assert adapter.main() == 0
        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "candidate_not_approved"
        assert output.exists() == (operation != "preview")
