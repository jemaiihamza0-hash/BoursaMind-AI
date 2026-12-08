"""Opt-in reviewer access to hash-pinned offline financial extraction packages."""
from collections import defaultdict
from pathlib import Path
import json

from .data_lake import digest
from .financial_review_auth import ReviewDenied


def packages(policy):
    config = policy.get("financial_scaling_inventory")
    if config is None:
        return []
    configs = config if isinstance(config, list) else [config]
    if len(configs) > 8:
        raise ReviewDenied("Too many scaling inventories configured")
    return _packages(policy, [row for config in configs for row in _read_inventory(config)])


def _read_inventory(config):
    if not isinstance(config, dict) or not isinstance(config.get("path"), str):
        raise ReviewDenied("Invalid scaling inventory configuration")
    path = Path(config["path"])
    if not path.is_absolute() or not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ReviewDenied("Scaling inventory is unavailable")
    from hashlib import sha256
    data = path.read_bytes()
    if sha256(data).hexdigest() != config.get("sha256"):
        raise ReviewDenied("Scaling inventory checksum mismatch")
    inventory = json.loads(data)
    candidates = inventory["candidates"] + inventory.get("prior_corporate_candidate_rows", [])
    return [row | {"validation_checks": [check for check in inventory.get("sitex_arithmetic", [])
                                        if row.get("issuer") == "SITEX"
                                        and check["period"] == row["observation_date"]] +
                    [check for check in inventory.get("accounting_checks", [])
                     if (check["issuer"], check["digest"], check["period"], check["scope"], check["statement"])
                     == (row.get("issuer"), row["source_sha256"], row["observation_date"],
                         row["scope"], row.get("statement"))]} for row in candidates]


def _packages(policy, rows):
    from .financial_review import hash_record
    admitted = {}
    groups = defaultdict(list)
    source_matches = {}
    for row in rows:
        checksum = row["source_sha256"]
        grant = policy["documents"].get(checksum, {})
        issuer = row.get("issuer") or row.get("issuer_hint")
        extra = grant.get("diagnostic_issuers", [])
        if (not issuer or (grant.get("issuer") != issuer and (not isinstance(extra, list) or issuer not in extra))
                or grant.get("diagnostic_retrieval_allowed") is not True):
            continue
        if checksum not in source_matches:
            original = Path(grant["path"])
            source_matches[checksum] = (original.is_absolute() and original.is_file() and digest(original) == checksum)
        if not source_matches[checksum]:
            continue
        payload = dict(issuer=issuer, digest=checksum, period=row["observation_date"], scope=row["scope"],
                       metric=row["metric"], currency=row.get("currency", "TND"), value=row["value"],
                       label=row.get("label"), raw=row["raw"], page=row["page"], reporting_year=row.get("reporting_year"),
                       bbox=row.get("bbox", row.get("bbox_pdf_points")), scale=row.get("scale"),
                       extraction_version=row.get("extraction_version", "financial-scaling-v1"),
                       extraction_method=row.get("extraction_method"),
                       visual_reference_match=row.get("visual_reference_match", False),
                       structural_status="review_required",
                       source_rights=dict(public_use="unknown", commercial="unknown", training="unknown"),
                       uncertainty="Confirm exact cell, issuer, statement scope, publication and rights.")
        identity = hash_record(payload)
        if identity in admitted:
            continue
        packet = {"candidate": {"evidence_id": identity, "kind": "native_or_ocr_candidate", "payload": payload},
                  "checks": [], "validation_checks": row["validation_checks"],
                  "corroboration": [], "source_cells": [], "decision_history": []}
        if "candidate_id" in row and "metric_certainty" in row:
            packet["context"] = {key: row[key] for key in (
                "candidate_id", "period_type", "metric_definition", "metric_certainty",
                "date_certainty", "scope_certainty", "missing_evidence", "review_priority",
                "conflict_status", "cross_source_status", "row", "column", "isin", "source_path",
            ) if key in row}
        admitted[identity] = packet
        groups[issuer, payload["period"], payload["reporting_year"], payload["scope"],
               payload["metric"], payload["currency"]].append(packet)
    for values in groups.values():
        if len({item["candidate"]["payload"]["value"] for item in values}) > 1:
            for item in values:
                item["conflicts"] = [alternative["candidate"] for alternative in values if alternative is not item]
    return list(admitted.values())
