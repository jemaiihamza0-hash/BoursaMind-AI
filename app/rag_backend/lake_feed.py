"""Bounded JSON Lines handoff for operator-authorized collector exports."""
import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
import re
from pathlib import Path
from hashlib import sha256
import shutil
from tempfile import TemporaryDirectory

from .data_lake import Lake, digest
from app.config import LAKE_ROOT
from .lake_models import CorporateAction, EconomicObservation, MarketSession, Security

CONTRACTS = {
    "market": (MarketSession, ("security_id", "session")),
    "securities": (Security, ("security_id", "effective_from")),
    "corporate": (CorporateAction, ("action_id",)),
    "economic": (EconomicObservation, ("series_id", "period_end", "published_at")),
}
MAX_BYTES = 16 * 1024**2
MAX_ROWS = 100_000
SCHEMA_VERSION = "boursamind-market-jsonl/1"
MARKET_CATEGORIES = {"market", "securities", "corporate"}


class FeedBusy(RuntimeError):
    pass


class FeedConflict(ValueError):
    pass


@contextmanager
def feed_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".feed.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise FeedBusy("feed_import_busy") from exc
        yield


def journal(lake, source, checksum, category, status, detail=None):
    with closing(lake.connect()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS feed_import_events (
                   id INTEGER PRIMARY KEY, source TEXT NOT NULL, digest TEXT NOT NULL,
                   category TEXT NOT NULL, schema_version TEXT NOT NULL,
                   status TEXT NOT NULL, detail TEXT, recorded_at TEXT NOT NULL)""")
        last = db.execute("""SELECT status,detail FROM feed_import_events
                         WHERE source=? AND digest=? ORDER BY id DESC LIMIT 1""", (source, checksum)).fetchone()
        if last != (status, detail):
            db.execute("""INSERT INTO feed_import_events
                       (source,digest,category,schema_version,status,detail,recorded_at)
                       VALUES (?,?,?,?,?,?,?)""", (
                source, checksum, category, SCHEMA_VERSION, status, detail,
                datetime.now(timezone.utc).isoformat(),
            ))


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def _check_security_windows(rows):
    ends = {}
    for row in sorted(rows, key=lambda item: item.effective_from):
        for key in (("issuer", row.issuer_id), ("security", row.security_id),
                    ("symbol", row.symbol), ("isin", row.isin)):
            if key[1] is None:
                continue
            if key in ends and row.effective_from <= ends[key]:
                raise FeedConflict("Overlapping security identity")
            ends[key] = row.effective_to or date.max


def import_feed(lake, source, path, category, expected_sha256, *, schema_version=SCHEMA_VERSION):
    if (schema_version != SCHEMA_VERSION or category not in CONTRACTS or
            not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)):
        raise ValueError("Unsupported feed version, category or checkpoint")
    path = Path(path)
    with feed_lock(lake.root):
        with closing(lake.connect()) as db:
            registration = db.execute("SELECT metadata FROM sources WHERE id=?", (source,)).fetchone()
        metadata = json.loads(registration[0]) if registration else {}
        if (metadata.get("category") != category or metadata.get("status") != "local_allowed"
                or (category in MARKET_CATEGORIES and (
                    metadata.get("feed_schema_version") != schema_version or
                    expected_sha256 not in metadata.get("approved_feed_sha256", [])))):
            raise ValueError("Feed checkpoint is not approved for this source")
        if metadata.get("synthetic") is True and lake.root == LAKE_ROOT.resolve():
            raise ValueError("Synthetic feed is restricted to an isolated lake")
        if not _existing_manifest(lake, source, category, expected_sha256):
            journal(lake, source, expected_sha256, category, "RECEIVED")
        try:
            manifest = _import_feed(lake, source, path, category, expected_sha256, metadata)
        except (ValueError, KeyError, TypeError) as exc:
            journal(lake, source, expected_sha256, category, "QUARANTINED",
                    "conflicting_records" if isinstance(exc, FeedConflict) else "invalid_feed")
            raise ValueError("Feed quarantined; inspect the source file") from exc
        except Exception:
            journal(lake, source, expected_sha256, category, "RETRY_REQUIRED", "processing_failed")
            raise
        journal(lake, source, expected_sha256, category, "NORMALIZED", manifest["version"])
        return manifest


def _existing_manifest(lake, source, category, checksum):
    version = sha256(f"{SCHEMA_VERSION}:{category}:{source}:{checksum}".encode()).hexdigest()
    return (lake.root / "normalized" / category / version / "manifest.json").is_file()


def _check_admitted_conflicts(lake, category, source, raw, metadata, seen, securities):
    if category not in {"market", "securities"} or metadata.get("market_analytics_allowed") is not True:
        return
    from .market_reasoning import admitted_releases

    model, fields = CONTRACTS[category]
    provenance = {"source_id", "source_sha256", "retrieved_at", "published_at"}
    current = {key: json.loads(value) for key, value in seen.items()}
    by_identity = {(row.security_id, row.effective_from): row for row in securities}
    for _, checksum, rows in admitted_releases(
            lake.root, category, synthetic_fixture=metadata.get("synthetic") is True):
        for data in rows:
            if checksum == raw and data["source_id"] == source:
                continue
            row = model.model_validate(data)
            key = tuple(getattr(row, name) for name in fields)
            if key in current:
                previous = model.model_validate(current[key])
                if previous.model_dump(exclude=provenance) != row.model_dump(exclude=provenance):
                    raise FeedConflict("Conflicting admitted checkpoint")
            elif category == "securities":
                by_identity.setdefault(key, row)
    if category == "securities":
        _check_security_windows(by_identity.values())


def _import_feed(lake, source, path, category, expected_sha256, metadata):
    import duckdb

    model, keys = CONTRACTS[category]
    if path.stat().st_size > MAX_BYTES or digest(path) != expected_sha256:
        raise ValueError("Feed exceeds size limit or failed SHA-256 preflight")
    lake.root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(lake.root).free - MAX_BYTES * 8 < lake.reserve:
        raise ValueError("Feed would breach storage reserve")
    raw = lake.ingest(source, path, expected_sha256=expected_sha256)
    if raw != expected_sha256:
        raise ValueError("Feed changed after preflight")
    destination = lake.root / "normalized" / category
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination) as temp:
        staging = Path(temp)
        normalized = staging / "rows.jsonl"
        seen = {}
        securities = []
        available = 0
        with (lake.root / "raw" / raw[:2] / raw).open("rb") as incoming:
            # One bounded file is the checkpoint unit.
            data = incoming.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or sha256(data).hexdigest() != raw:
            raise ValueError("Raw feed failed integrity check")
        with normalized.open("w", encoding="utf-8", newline="\n") as output:
            for number, line in enumerate(data.splitlines(), 1):
                if number > MAX_ROWS:
                    raise ValueError("Feed exceeds row limit")
                row = json.loads(line, parse_float=Decimal, object_pairs_hook=_unique_fields)
                if not isinstance(row, dict):
                    raise ValueError("Feed record must be an object")
                if "source_id" in row or "source_sha256" in row:
                    raise ValueError("Feed provenance is assigned by the importer")
                if category == "market" and not {"currency", "price_basis", "instrument_type", "price_unit"} <= row.keys():
                    raise ValueError("Market records must declare currency, instrument and price basis")
                record = model.model_validate(row | {"source_id": source, "source_sha256": raw})
                if category == "market" and metadata.get("market_analytics_allowed") is True:
                    if (record.security_id not in metadata.get("security_ids", [])
                            or record.session.isoformat() not in metadata.get("trading_calendar", [])):
                        raise ValueError("Market record lacks an admitted security or calendar date")
                key = tuple(getattr(record, name) for name in keys)
                serialized = json.dumps(record.model_dump(mode="json"), sort_keys=True)
                if key in seen:
                    if seen[key] != serialized:
                        raise FeedConflict("Conflicting records within feed")
                    continue
                if category == "securities":
                    securities.append(record)
                seen[key] = serialized
                available += record.published_at is not None
                output.write(serialized + "\n")
        _check_security_windows(securities)
        _check_admitted_conflicts(lake, category, source, raw, metadata, seen, securities)
        empty_attested = (category == "corporate" and not seen and not data.strip()
                          and metadata.get("market_analytics_allowed") is True
                          and any(item.get("sha256") == raw and item.get("complete") is True
                                  for item in metadata.get("action_coverage", [])))
        if not seen and not empty_attested:
            raise ValueError("Empty feed")
        release_id = sha256(f"{SCHEMA_VERSION}:{category}:{source}:{raw}".encode()).hexdigest()
        release = destination / release_id
        if not release.exists():
            publish = staging / "publish"
            publish.mkdir()
            artifact = publish / "records.parquet"
            with duckdb.connect(config={"memory_limit": "256MB", "threads": "2"}) as db:
                # Keep exact decimals and explicit nulls in the canonical JSON payload.
                if empty_attested:
                    db.execute("""COPY (SELECT NULL::JSON AS record WHERE FALSE)
                               TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""", [str(artifact)])
                else:
                    db.execute("""COPY (SELECT json AS record FROM read_json_objects(?,
                        format='newline_delimited')) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
                               [str(normalized), str(artifact)])
            manifest = {"version": release_id, "source": source, "source_sha256": raw,
                        "category": category, "schema_version": SCHEMA_VERSION,
                        "trust": "NORMALIZED", "rows": len(seen),
                        "known_publication": available, "training_eligible_rows": 0,
                        "parquet_sha256": digest(artifact)}
            (publish / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
            try:
                os.rename(publish, release)
            except FileExistsError:
                pass
        manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        if ((manifest["version"], manifest["source"], manifest["category"], manifest["source_sha256"],
             manifest["schema_version"]) != (release_id, source, category, raw, SCHEMA_VERSION)
                or digest(release / "records.parquet") != manifest["parquet_sha256"]):
            raise ValueError("Existing release failed integrity check")
        return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--category", required=True, choices=CONTRACTS)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--schema-version", default=SCHEMA_VERSION)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    print(json.dumps(import_feed(Lake(args.root), args.source, args.file, args.category, args.sha256,
                                 schema_version=args.schema_version)))


if __name__ == "__main__":
    main()
