"""Prioritize human review of source-pinned quarantine candidates."""
from collections import Counter
from contextlib import closing
import json
import sqlite3


def queue(root, *, approved, limit):
    """Read only documents explicitly allowed for this review operation."""
    catalog = root / "catalog.sqlite"
    with closing(sqlite3.connect(catalog.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        cursor = db.execute("""
            SELECT id, payload FROM bvmt_quality_candidates
            WHERE json_extract(payload,'$.source_sha256') IN (SELECT value FROM json_each(?))
            AND json_extract(payload,'$.disposition')='quarantine'
            ORDER BY id
        """, (json.dumps(sorted(approved)),))
        records = [(key, json.loads(payload)) for key, payload in cursor]
    coverage = Counter((row["family"], row["entity"]) for _, row in records)
    ranked = []
    for key, row in records:
        family, entity = row["family"], row["entity"]
        reasons = []
        priority = {"indices": 30, "financial_geometry": 30, "block_activity": 20,
                    "fund_nav": 10}.get(family, 0)
        if row.get("supersedes_value") is not None:
            priority += 25
            reasons.append("check_original_and_corrected_readings")
        if row.get("arithmetic_check"):
            priority += 10
            reasons.append("review_reported_block_terms")
        if row.get("extraction_method") in {"pdf_native", "pdf_native_geometry", "pdf_native_block_table"}:
            priority += 3
            reasons.append("review_native_filing_cell")
        if family == "financial_geometry" or (family == "fund_nav" and not row.get("provisional_fund_id")):
            priority += 15
            reasons.append("verify_authoritative_identifier")
        if not row.get("publication_date"):
            priority += 5
            reasons.append("obtain_publication_evidence")
        if coverage[family, entity] <= 5:
            priority += 10
            reasons.append("review_sparse_entity_coverage")
        source = {field: row[field] for field in ("source_sha256", "source_path", "page",
                                                  "sheet", "cell", "date_cell") if row.get(field) is not None}
        ranked.append(dict(id=key, priority=priority, reasons=reasons, family=family, entity=entity,
                           metric=row["metric"], observation_date=row["observation_date"], source=source,
                           extraction_method=row.get("extraction_method", "xlsx_xml"),
                           source_backed=True,
                           structural_check="arithmetic_consistent" if row.get("arithmetic_check") else "requires_review",
                           human_approval="pending", training_eligible=False))
    ranked.sort(key=lambda row: (-row["priority"], row["id"]))
    return ranked[:limit]
