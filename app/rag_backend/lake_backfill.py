"""Run a checksum-pinned, bounded pilot from an operator-supplied local manifest."""
import argparse
import json
from pathlib import Path
import shutil

from .data_lake import Lake, digest
from .financial_extraction import MAX_BYTES, extract, fingerprint
from .financial_models import ExtractRequest
from .financial_store import FinancialStore
from .lake_analytics import export_statements


def import_filings(lake, store, source_id, base, entries, byte_limit):
    if not 1 <= len(entries) <= 30 or not 1 <= byte_limit <= 512 * 1024**2:
        raise ValueError("Pilot exceeds file or byte limit")
    files = []
    total = 0
    base = base.resolve()
    for entry in entries:
        path = (base / entry["file"]).resolve()
        if not path.is_relative_to(base) or path.suffix.lower() != ".pdf":
            raise ValueError("Expected a PDF inside the approved input directory")
        size = path.stat().st_size
        total += size
        if total > byte_limit or size > MAX_BYTES or digest(path) != entry["sha256"]:
            raise ValueError("PDF failed size or SHA-256 policy")
        files.append((entry, path, ExtractRequest(document_id=path.name, company=entry["issuer"],
                                                  company_name=entry["issuer_name"])))
    lake.root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(lake.root).free - total < lake.reserve:
        raise ValueError("Pilot would breach storage reserve")
    results = []
    for entry, path, request in files:
        checksum = entry["sha256"]
        existing = store.by_hash(checksum)
        if existing and (existing.company != request.company.upper()
                         or existing.company_name != request.company_name):
            raise ValueError("Document is already assigned to another issuer identity")
        raw = lake.ingest(source_id, path)
        if raw != checksum:
            raise ValueError("Source changed after pilot preflight")
        if existing is None:
            with (lake.root / "raw" / raw[:2] / raw).open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES or fingerprint(data) != checksum:
                raise ValueError("Raw filing failed integrity check")
            existing, duplicate = store.save(extract(data, request, checksum))
        else:
            duplicate = True
        if existing.company != request.company.upper() or existing.company_name != request.company_name:
            raise ValueError("Document is already assigned to another issuer identity")
        results.append({"issuer": existing.company, "sha256": checksum, "duplicate": duplicate,
                        "rows": len(existing.observations),
                        "native_verified": sum(r.status == "VERIFIED" for r in existing.observations)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    plan = json.loads(args.manifest.read_text(encoding="utf-8"))
    lake = Lake(args.root)
    results = import_filings(lake, FinancialStore(args.database), plan["source"],
                             args.input, plan["files"], plan["byte_limit"])
    print(json.dumps({"filings": results, "release": export_statements(lake, args.database)}))


if __name__ == "__main__":
    main()
