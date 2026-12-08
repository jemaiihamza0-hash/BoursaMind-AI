"""Analytical projections of existing statement snapshots."""
from contextlib import closing
import json
import os
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .data_lake import digest


def fundamental_export(dataset, policy, train_end, validation_end, test_end):
    """Create a chronological, permitted feature corpus from Mission 7 Gold."""
    from datetime import date, datetime, timezone
    from .financial_gold import verify_gold
    from .financial_review import hash_record

    cutoffs = [date.fromisoformat(value) for value in (train_end, validation_end, test_end)]
    if not cutoffs[0] < cutoffs[1] < cutoffs[2] or not verify_gold(dataset):
        raise ValueError("Invalid cutoffs or Gold integrity")
    rows = []
    for row in dataset["facts"]:
        source = policy["documents"].get(row["digest"], {})
        if source.get("training_allowed") is not True or source.get("synthetic") is not False:
            continue
        published = row.get("publication_date")
        if not published or published != source.get("publication_date"):
            continue
        disclosure = date.fromisoformat(published)
        if disclosure < date.fromisoformat(row["period"]):
            raise ValueError("Publication predates fiscal period end")
        verified = datetime.fromisoformat(row["verification_date"])
        if verified.tzinfo is None:
            raise ValueError("Verification timestamp lacks a timezone")
        available = max(disclosure, verified.astimezone(timezone.utc).date())
        for cutoff, split in zip(cutoffs, ("train", "validation", "test")):
            if available <= cutoff:
                rows.append(row | {"available_on": available.isoformat(), "split": split})
                break
    content = {"id": "bvmt-fundamental-features", "objective": "Fundamental feature engineering",
               "features": ["metric", "value", "currency", "scope"], "target": None,
               "gold_version": dataset["version"], "cutoffs": [d.isoformat() for d in cutoffs],
               "missing_policy": "Exclude unknown publication dates and preserve missing metrics",
               "rows": rows}
    return content | {"sha256": hash_record(content)}


def export_statements(lake, database):
    import duckdb

    lake.root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(lake.root).free - database.stat().st_size * 4 < lake.reserve:
        raise ValueError("Storage reserve would be breached")
    destination = lake.root / "normalized" / "statements"
    destination.mkdir(parents=True, exist_ok=True)
    records = 0
    issuers, years = set(), set()
    with TemporaryDirectory(dir=destination) as work:
        from pathlib import Path
        work = Path(work)
        lines = work / "rows.jsonl"
        output = work / "parquet"
        verified = 0
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with lines.open("w", encoding="utf-8") as stream:
                for checksum, payload in source.execute(
                        "SELECT digest,payload FROM financial_documents ORDER BY digest"):
                    snapshot = json.loads(payload)
                    for row in snapshot["observations"]:
                        issuer = snapshot["company"]
                        year = int(row["period"][:4])
                        if row["source"]["document_hash"] != checksum:
                            raise ValueError("Statement source digest mismatch")
                        row.update(issuer=issuer, year=year, document_sha256=checksum)
                        stream.write(json.dumps(row, sort_keys=True) + "\n")
                        records += 1
                        verified += row["status"] == "VERIFIED"
                        issuers.add(issuer)
                        years.add(year)
        if not records:
            return {"rows": 0}
        version = digest(lines)
        release = destination / version
        if not release.exists():
            with duckdb.connect(config={"memory_limit": "512MB", "threads": "2",
                                        "temp_directory": str(work / "spill")}) as db:
                db.execute("""COPY (SELECT * FROM read_json_auto(?, sample_size=-1))
                    TO ? (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY(year))""",
                           [str(lines), str(output)])
            manifest = {"version": version, "rows": records, "issuers": sorted(issuers),
                        "years": sorted(years), "native_verified": verified,
                        "gold": False, "training_eligible_rows": 0, "files": {
                            p.relative_to(output).as_posix(): {"sha256": digest(p), "bytes": p.stat().st_size}
                            for p in sorted(output.rglob("*.parquet"))}}
            (output / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
            os.rename(output, release)
        return json.loads((release / "manifest.json").read_text(encoding="utf-8"))
