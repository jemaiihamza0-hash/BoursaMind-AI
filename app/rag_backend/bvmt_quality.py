"""Reconcile pinned BVMT evidence and stage additions without changing trusted datasets."""
from collections import Counter, defaultdict
from contextlib import closing
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3

import pymupdf

from .bvmt_deep import (
    ISIN, VERSION, candidate, document_date, restore_index_cell, statement_columns, workbook_records,
)
from .data_lake import digest
from .financial_extraction import amount, clean


def reconcile(group, source):
    fixes = []
    originals = []
    for row in group["sources"]:
        if row.get("bbox") and row["extraction_method"] == "pdf_native":
            with pymupdf.open(source / row["source_path"]) as doc:
                fix = restore_index_cell(doc[row["page"]-1].get_text("words"), row["bbox"])
            if fix:
                fixes.append({"source": row, "corrected_value": str(fix[0]), "original_words": fix[1]})
                continue
        originals.append(Decimal(row["value"]))
    values = set(originals + [Decimal(fix["corrected_value"]) for fix in fixes])
    resolved = bool(fixes and originals and len(values) == 1)
    return group | {"status": "resolved_extraction_error" if resolved else "unresolved",
                    "cause": "thousands group split into separate PDF words" if fixes else None,
                    "corrected_value": str(next(iter(values))) if resolved else None,
                    "corrections": fixes, "training_eligible": False}


def stable_id(name, manager):
    identity = " ".join(name.casefold().split()), " ".join(manager.casefold().split())
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def block_trades(page):
    """Read explicitly reported block quantities and monetary volume."""
    words = page.get_text("words")
    day = document_date(page.get_text())
    if not day:
        return
    for anchor in (w for w in words if w[4] == "BLOCS"):
        for header in (w for w in words if w[4] == "Volume" and 5 < w[1]-anchor[1] < 45):
            columns = {clean(w[4]): w[0] for w in words if abs(w[1]-header[1]) < 2}
            if not {"quantite", "cours", "volume"} <= columns.keys():
                continue
            q, p, v = (columns[key]-10 for key in ("quantite", "cours", "volume"))
            if not q < p < v:
                continue
            for marker in (w for w in words if ISIN.fullmatch(w[4]) and 3 < w[1]-header[1] < 170):
                row = sorted((w for w in words if abs(w[1]-marker[1]) < 2), key=lambda w: w[0])
                raw = [" ".join(w[4] for w in row if left <= w[0] < right)
                       for left, right in [(q,p), (p,v), (v, page.rect.width)]]
                quantity, price, turnover = map(amount, raw)
                if (quantity is None or price is None or turnover is None or quantity <= 0
                        or quantity != quantity.to_integral() or price <= 0 or quantity*price != turnover):
                    continue
                for metric, value, unit, cell_text in zip(("block_quantity", "block_turnover"),
                        (quantity, turnover), ("securities", "TND"), (raw[0], raw[2])):
                    yield candidate("block_activity", marker[4], metric, value, day, unit,
                                    page=page.number+1, table="MARCHE DE BLOCS", raw=cell_text,
                                    isin_bbox=marker[:4], reported_price=raw[1],
                                    arithmetic_check="reported quantity times price equals reported turnover")


def diagnostic_rows(root, family, entity, limit, *, approved):
    catalog = root / "catalog.sqlite"
    with closing(sqlite3.connect(catalog.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute("""
          SELECT payload FROM bvmt_quality_candidates
          WHERE family=? AND entity=? COLLATE NOCASE
          AND json_extract(payload,'$.source_sha256') IN (SELECT value FROM json_each(?))
          ORDER BY id LIMIT ?
        """, (family, entity, json.dumps(sorted(approved)), limit))]


def run(source, root, evaluation):
    manifest = evaluation / "BVMT_SOURCE_MANIFEST.csv"
    manifest_hash = digest(manifest)
    finance = root.parent / "processed/financial.db"
    finance_hash = digest(finance)
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        entries = list(csv.DictReader(stream))
    if {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()} != {x["relative_path"] for x in entries}:
        raise ValueError("Inventory differs from the pinned source tree")
    for entry in entries:
        if digest(source / entry["relative_path"]) != entry["sha256"]:
            raise ValueError(f"Source hash mismatch: {entry['relative_path']}")
    artifacts = evaluation / "datasets/bvmt-quality"
    artifacts.mkdir(parents=True, exist_ok=True)
    conflicts = []
    with (evaluation / "datasets/bvmt-deep-1/reconciliation.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            group = json.loads(line)
            if group["conflicting"]:
                conflicts.append(reconcile(group, source))
    (artifacts / "conflicts.json").write_text(json.dumps(conflicts, ensure_ascii=False, indent=2), encoding="utf8")
    nav_keys = defaultdict(set)
    nav_sources = defaultdict(list)
    fund_ids = set()
    counts = Counter()
    with closing(sqlite3.connect(root / "catalog.sqlite")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS bvmt_quality_candidates (
          id TEXT PRIMARY KEY, family TEXT NOT NULL, entity TEXT COLLATE NOCASE NOT NULL, payload TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS bvmt_quality_lookup ON bvmt_quality_candidates(family,entity)")
        baseline = Counter()
        pairs = set()
        dated_funds = set()
        financial_seen = set()
        financial_metrics = set()
        new_metrics = set()
        for payload, in db.execute("SELECT payload FROM bvmt_deep_candidates WHERE version=?", (VERSION,)):
            row = json.loads(payload)
            baseline[row["family"]] += 1
            day = row["observation_date"]
            if row["family"] == "equity":
                pairs.add((row["entity"], day))
            if row["family"] == "fund_nav" and day:
                baseline["dated_fund_nav"] += 1
                dated_funds.add(row["entity"])
            if row["family"] == "financial_geometry":
                financial_seen.add((row["source_sha256"], row["page"], row["metric"], day, row["value"]))
                financial_metrics.add(row["metric"])
        baseline.update(equity_pairs=len(pairs), equity_isins=len({isin for isin, _ in pairs}),
                        dated_fund_names=len(dated_funds), conflicts=len(conflicts))

        def stage(row):
            row.update(verification_status="unverified", disposition="quarantine", training_eligible=False,
                       publication_date=None, available_at=None, rights={
                           "storage": "operator_supplied_local_collection", "retrieval": "unknown",
                           "product": "unknown", "training": "unknown"})
            payload = json.dumps(row, ensure_ascii=False, sort_keys=True)
            key = hashlib.sha256(payload.encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO bvmt_quality_candidates VALUES (?,?,?,?)",
                       (key, row["family"], row["entity"], payload))

        for group in conflicts:
            for fix in group["corrections"]:
                if group["status"] == "resolved_extraction_error":
                    stage(fix["source"] | {"value": fix["corrected_value"], "repair_evidence": fix["original_words"],
                                           "supersedes_value": fix["source"]["value"]})
        previous_summary = artifacts / "summary.json"
        prior = json.loads(previous_summary.read_text(encoding="utf8")) if previous_summary.exists() else {}
        reused_layouts = prior.get("manifest_sha256") == manifest_hash
        bulletin_layouts = prior["bulletin_activity_layouts"] if reused_layouts else []
        for entry in entries:
            if entry["exact_duplicate_of"]:
                continue
            relative = entry["relative_path"]
            if entry["document_type"] == "financial_statement":
                with pymupdf.open(source / relative) as doc:
                    for page in doc:
                        for row in statement_columns(page, page.get_text(), page.number+1, entry["filename"]):
                            key = (entry["sha256"], row["page"], row["metric"], row["observation_date"], row["value"])
                            if key in financial_seen:
                                continue
                            financial_seen.add(key)
                            counts["new_financial_candidates"] += 1
                            new_metrics.add(row["metric"])
                            stage(row | {"source_path": relative, "source_sha256": entry["sha256"],
                                         "extraction_method": "pdf_native_geometry"})
            if entry["document_type"] == "official_bulletin" and not reused_layouts:
                with pymupdf.open(source / relative) as doc:
                    for page in doc:
                        text = clean(page.get_text())
                        if ("code isin" in text and re.search(r"\b(volume|quantite|transactions|capitaux echanges)\b", text)):
                            bulletin_layouts.append({"source_path": relative, "page": page.number+1,
                                                     "status": "requires_column_validation"})
            if entry["document_type"] != "fund_nav":
                continue
            for row in workbook_records(source / relative):
                if not row["observation_date"] or not row["date_cell"]:
                    continue
                counts["dated_valuations"] += 1
                if row["manager"]:
                    fund = stable_id(row["entity"], row["manager"])
                    fund_ids.add(fund)
                    nav_keys[fund, row["observation_date"]].add(Decimal(row["value"]))
                    nav_sources[fund, row["observation_date"]].append(
                        {"path": relative, "sha256": entry["sha256"], "sheet": row["sheet"],
                         "cell": row["cell"], "date_cell": row["date_cell"], "value": row["value"]})
                    row["provisional_fund_id"] = fund
                stage(row | {"source_path": relative, "source_sha256": entry["sha256"]})
        checksums = {entry["relative_path"]: entry["sha256"] for entry in entries}
        block_pairs = set()
        for layout in bulletin_layouts:
            relative = layout["source_path"]
            with pymupdf.open(source / relative) as doc:
                rows = list(block_trades(doc[layout["page"]-1]))
            layout["block_fields_recovered"] = len(rows)
            for row in rows:
                counts[row["metric"]] += 1
                block_pairs.add((row["entity"], row["observation_date"]))
                stage(row | {"source_path": relative, "source_sha256": checksums[relative],
                             "extraction_method": "pdf_native_block_table"})
        counts["block_isin_date_pairs"] = len(block_pairs)
        counts["new_financial_metrics"] = len(new_metrics-financial_metrics)
        counts.update(provisional_funds=len(fund_ids), fund_date_pairs=len(nav_keys),
                      single_value_fund_dates=sum(len(values)==1 for values in nav_keys.values()),
                      conflicting_fund_dates=sum(len(values)>1 for values in nav_keys.values()),
                      repeated_fund_dates=sum(len(rows)>1 for rows in nav_sources.values()),
                      staged=db.execute("SELECT count(*) FROM bvmt_quality_candidates").fetchone()[0])
    with (artifacts / "fund_reconciliation.jsonl").open("w", encoding="utf8") as stream:
        for (fund, day), rows in sorted(nav_sources.items()):
            if len(rows) > 1:
                stream.write(json.dumps({"fund_id": fund, "date": day, "sources": rows,
                                         "conflicting": len(nav_keys[fund, day]) > 1},
                                        ensure_ascii=False)+"\n")
    for entry in entries:
        if digest(source / entry["relative_path"]) != entry["sha256"]:
            raise ValueError("Source changed during processing")
    if digest(finance) != finance_hash or digest(manifest) != manifest_hash:
        raise ValueError("Protected baseline changed")
    integrity = []
    for database in (root / "catalog.sqlite", finance):
        with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            integrity.append(db.execute("PRAGMA integrity_check").fetchone()[0])
    output = dict(baseline=baseline, after=counts, conflicts_resolved=sum(
        group["status"] == "resolved_extraction_error" for group in conflicts),
        source_hashes_verified=len(entries), financial_db_sha256=finance_hash,
        manifest_sha256=manifest_hash, integrity=integrity, bulletin_activity_layouts=bulletin_layouts)
    (artifacts / "summary.json").write_text(json.dumps(output, indent=2), encoding="utf8")


if __name__ == "__main__":
    run(Path("../data"), Path("data/lake"), Path("evaluation"))
