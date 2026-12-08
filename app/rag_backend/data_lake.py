"""Local, content-addressed financial lake. Mission 7 remains the Gold authority."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile


CATEGORIES = {"documents", "market", "securities", "statements", "corporate", "economic",
              "retrieval_evaluation", "qa_evaluation"}
RESERVE = 20 * 1024**3


def digest(path):
    with path.open("rb") as stream:
        return sha256_file(stream)


def sha256_file(stream):
    from hashlib import file_digest
    return file_digest(stream, "sha256").hexdigest()


class Lake:
    def __init__(self, root, reserve=RESERVE):
        self.root = Path(root).resolve()
        self.reserve = reserve

    def connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.root / "catalog.sqlite", timeout=30)
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY, metadata TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS imports (
                source TEXT, digest TEXT, filename TEXT, bytes INTEGER,
                retrieved_at TEXT, status TEXT, detail TEXT,
                PRIMARY KEY(source,digest))""")
        return db

    def register(self, source, metadata):
        required = {"provider", "category", "uri", "access_method", "license",
                    "commercial_allowed", "training_allowed", "status"}
        if (not required <= metadata.keys() or metadata["category"] not in CATEGORIES
                or metadata["status"] not in {"local_allowed", "unavailable"}
                or any(type(metadata[key]) is not bool
                       for key in ("commercial_allowed", "training_allowed"))):
            raise ValueError("Invalid source metadata")
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO sources VALUES (?,?)", (source, json.dumps(metadata, sort_keys=True)))

    def ingest(self, source, path, *, expected_sha256=None):
        path = Path(path)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT metadata FROM sources WHERE id=?", (source,)).fetchone()
            if not row or json.loads(row[0])["status"] != "local_allowed":
                raise ValueError("Source is not enabled for local import")
            size = path.stat().st_size
            checksum = digest(path)
            if expected_sha256 is not None and checksum != expected_sha256:
                raise ValueError("Source changed during import")
            if db.execute("SELECT 1 FROM imports WHERE source=? AND digest=?",
                          (source, checksum)).fetchone():
                target = self.root / "raw" / checksum[:2] / checksum
                if not target.is_file() or digest(target) != checksum:
                    raise ValueError("Checkpoint raw object failed integrity check")
                return checksum
            target = self.root / "raw" / checksum[:2] / checksum
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                if shutil.disk_usage(self.root).free - size < self.reserve:
                    raise ValueError("Storage reserve would be breached")
                with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                    staging = Path(temp.name)
                    try:
                        with path.open("rb") as original:
                            shutil.copyfileobj(original, temp, length=1024**2)
                        temp.flush()
                        os.fsync(temp.fileno())
                        temp.close()
                        if staging.stat().st_size != size or digest(staging) != checksum:
                            raise ValueError("Source changed during import")
                        os.replace(staging, target)
                    finally:
                        staging.unlink(missing_ok=True)
            elif digest(target) != checksum:
                raise ValueError("Existing raw object failed integrity check")
            db.execute("INSERT INTO imports VALUES (?,?,?,?,?,?,?)",
                       (source, checksum, path.name, size, datetime.now(timezone.utc).isoformat(),
                        "RAW", None))
        return checksum

    def statistics(self):
        if not (self.root / "catalog.sqlite").is_file():
            return {"configured": False}
        with closing(sqlite3.connect((self.root / "catalog.sqlite").as_uri() + "?mode=ro",
                                     uri=True)) as db:
            count, size = db.execute("""SELECT count(*),coalesce(sum(bytes),0)
                FROM (SELECT digest,max(bytes) bytes FROM imports GROUP BY digest)""").fetchone()
            sources = db.execute("""SELECT s.id, json_extract(s.metadata,'$.status'), max(i.retrieved_at)
                FROM sources s LEFT JOIN imports i ON i.source=s.id GROUP BY s.id ORDER BY s.id""")
            versions = []
            stored_bytes = size + (self.root / "catalog.sqlite").stat().st_size
            manifests = sorted(self.root.glob("normalized/statements/*/manifest.json"),
                               key=lambda path: (path.stat().st_mtime_ns, path), reverse=True)
            for index, manifest in enumerate(manifests):
                release = json.loads(manifest.read_text(encoding="utf-8"))
                stored_bytes += manifest.stat().st_size + sum(
                    file["bytes"] for file in release.get("files", {}).values())
                versions.append({key: release[key] for key in
                                 ("version", "rows", "issuers", "years", "native_verified")}
                                | {"latest": index == 0})
            feeds = []
            for category in ("market", "securities", "corporate", "economic"):
                for manifest in sorted(self.root.glob(f"normalized/{category}/*/manifest.json")):
                    release = json.loads(manifest.read_text(encoding="utf-8"))
                    stored_bytes += manifest.stat().st_size + (manifest.parent / "records.parquet").stat().st_size
                    feeds.append({key: release[key] for key in
                                  ("version", "source", "category", "rows", "known_publication",
                                   "training_eligible_rows")})
            return {"configured": True, "raw_objects": count, "raw_bytes": size,
                    "catalogued_bytes": stored_bytes,
                    "statement_versions": versions,
                    "feed_versions": feeds,
                    "disk_free_bytes": shutil.disk_usage(self.root).free,
                    "reserve_bytes": self.reserve,
                    "sources": [{"id": key, "status": status, "last_import_at": stamp}
                                for key, status, stamp in sources]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    register.add_argument("source")
    register.add_argument("metadata", type=Path)
    ingest = commands.add_parser("ingest")
    ingest.add_argument("source")
    ingest.add_argument("files", type=Path, nargs="+")
    commands.add_parser("stats")
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("database", type=Path)
    args = parser.parse_args()
    lake = Lake(args.root)
    if args.command == "register":
        lake.register(args.source, json.loads(args.metadata.read_text(encoding="utf-8")))
    elif args.command == "ingest":
        for path in args.files:
            print(lake.ingest(args.source, path))
    elif args.command == "snapshot":
        from .lake_analytics import export_statements
        print(json.dumps(export_statements(lake, args.database)))
    else:
        print(json.dumps(lake.statistics(), indent=2))


if __name__ == "__main__":
    main()
