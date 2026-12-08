"""Append-only decisions over immutable OCR evidence."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3

import pymupdf

from .financial_evidence import Cell, reconcile
from .financial_evidence_store import evidence_history
from .financial_review_auth import ReviewDenied
from .financial_validation import POSITIVE_EXPENSE_OPERATING_IDENTITY

CELL_KINDS = {"ocr_cell", "native_cell"}

BALANCE = {
    "assets": ("asset_components", "liability_components", "consolidated_balance", "reported_balance_total"),
    "revenue": ("operating_revenue",),
    "change_in_cash": ("cash_movement", "cash_rollforward"),
    "net_income": {
        "standalone": ("net_income_cash_flow_input",),
        "consolidated": ("group_income_allocation",),
    },
    "operating_income": {
        "standalone": ("standalone_operating_income",),
        "consolidated": ("consolidated_operating_income",),
    },
}
MAX_BYTES = 50 * 1024 * 1024


def encoded(value):
    return json.dumps(value, default=str, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def hash_record(value):
    return sha256(encoded(value).encode()).hexdigest()


def append_only(db, table):
    for action in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{action.lower()}_guard
                    BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'append-only'); END""")


def source_pdf(policy, digest, issuer):
    entry = policy["documents"].get(digest)
    if not entry or entry["issuer"] != issuer:
        raise ReviewDenied("Document and issuer are not in the local authorized registry")
    with Path(entry["path"]).open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or sha256(data).hexdigest() != digest:
        raise ReviewDenied("Source PDF failed the size or SHA-256 integrity check")
    return data


def bundle(db_path, digest, candidate_id, policy):
    history = evidence_history(db_path, digest)
    events = {event["evidence_id"]: event for event in history}
    event = events.get(candidate_id)
    if not event or event["kind"] not in CELL_KINDS:
        from .financial_scaling_review import packages
        for packet in packages(policy):
            candidate = packet["candidate"]
            if candidate["evidence_id"] == candidate_id and candidate["payload"]["digest"] == digest:
                with closing(sqlite3.connect(db_path)) as db:
                    for table, key in (("financial_review_decisions", "decision_history"),
                                       ("financial_review_deferrals", "deferral_history")):
                        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
                        if exists:
                            packet[key] = [json.loads(row[0]) for row in db.execute(
                                f"SELECT payload FROM {table} WHERE candidate_id=? ORDER BY rowid", (candidate_id,))]
                return packet, source_pdf(policy, digest, policy["documents"][digest]["issuer"])
        raise ReviewDenied("Candidate not found")
    cell = event["payload"]
    data = source_pdf(policy, digest, cell["issuer"])
    refs = [item for item in history if item["kind"] == "corroboration"
            and item["payload"].get("candidate") == candidate_id]
    # Include all required checks for the same statement, including those that use only its counterpart page.
    checks = [item for item in history if item["kind"] == "reconciliation"
              and all(item["payload"].get(k) == cell.get(k)
                      for k in ("issuer", "digest", "scope", "period", "currency"))
              and (item["payload"].get("statement") == cell.get("statement")
                   or cell.get("metric") == "net_income"
                   and item["payload"].get("statement") == "cross_statement")
              and item["payload"].get("version") == cell["extraction_version"]]
    checks = [item for item in checks if all(
        events.get(ref, {}).get("payload", {}).get("ocr_signature") == cell["ocr_signature"]
        for ref in item["payload"].get("evidence", []))]
    if event["kind"] == "native_cell":
        checks = [item for item in checks if candidate_id in item["payload"]["evidence"]]
    ids = {ref for item in checks for ref in item["payload"].get("evidence", [])}
    cells = [events[key] for key in sorted(ids | {candidate_id})
             if key in events and events[key]["kind"] == event["kind"]]
    key = fact_identity(cell)
    with closing(sqlite3.connect(db_path)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_decisions'").fetchone()
        history_rows = db.execute("SELECT payload FROM financial_review_decisions WHERE fact_key=? ORDER BY rowid",
                                  (key,)).fetchall() if exists else []
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_deferrals'").fetchone()
        deferrals = db.execute("SELECT payload FROM financial_review_deferrals WHERE candidate_id=? ORDER BY rowid",
                               (candidate_id,)).fetchall() if exists else []
    return {"candidate": event, "checks": checks, "corroboration": refs, "source_cells": cells,
            "decision_history": [json.loads(row[0]) for row in history_rows],
            "deferral_history": [json.loads(row[0]) for row in deferrals]}, data


def fact_identity(cell):
    return hash_record([cell[k] for k in ("issuer", "scope", "period", "metric", "currency", "digest")])


def event_hash(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def approval_controls(packet):
    candidate = packet["candidate"]
    cell = candidate["payload"]
    required = BALANCE.get(cell["metric"])
    if isinstance(required, dict):
        required = required.get(cell.get("scope"))
    if candidate["kind"] == "native_cell":
        from .financial_native_backfill import METHOD, TARGETS

        if (cell.get("method"), cell.get("extraction_version"), cell.get("statement")) != (
                METHOD, METHOD, "income_statement") or cell.get("metric") not in TARGETS:
            raise ReviewDenied("Unsupported native candidate provenance")
        if (cell["metric"], cell["scope"]) == ("operating_income", "standalone"):
            alternate = POSITIVE_EXPENSE_OPERATING_IDENTITY[0]
            if any(row["payload"]["rule"] == alternate for row in packet["checks"]):
                required = (alternate,)
    if not required:
        raise ReviewDenied("No approval protocol exists for this metric")
    if cell["metric"] == "assets" and (cell["scope"], cell["statement"]) != ("consolidated", "balance_sheet"):
        raise ReviewDenied("Asset approval currently requires a consolidated balance sheet")
    if not all(cell.get(k) for k in ("issuer", "digest", "label", "raw", "header_raw", "period", "scope",
                                     "bbox", "label_bbox", "header_bbox", "ocr_signature", "extraction_version")):
        raise ReviewDenied("Incomplete candidate provenance")
    by_rule = {}
    for rule in required:
        found = [row for row in packet["checks"] if row["payload"]["rule"] == rule]
        if len(found) != 1 or found[0]["payload"]["result"] != "passed":
            raise ReviewDenied(f"Missing, conflicting or non-passing control: {rule}")
        by_rule[rule] = found[0]
    inputs = {candidate["evidence_id"]} | {key for row in by_rule.values() for key in row["payload"]["evidence"]}
    return by_rule, inputs


def approved_evidence(packet, data, confirmed):
    candidate = packet["candidate"]
    cell = candidate["payload"]
    by_rule, inputs = approval_controls(packet)
    cells = {row["evidence_id"]: row["payload"] for row in packet["source_cells"]}
    if inputs != set(confirmed) or not inputs <= cells.keys():
        raise ReviewDenied("Explicit confirmation of every required source cell is mandatory")
    if not any(candidate["evidence_id"] in row["payload"]["evidence"] for row in by_rule.values()):
        raise ReviewDenied("The candidate is not bound to a passing control")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for key in inputs:
                source = cells[key]
                if (source["digest"] != cell["digest"] or source["issuer"] != cell["issuer"]
                        or source["period"] != cell["period"] or source["scope"] != cell["scope"]
                        or source["currency"] != "TND"
                        or (source["statement"] != cell["statement"] and not (
                            cell["metric"] == "net_income" and cell["scope"] == "standalone"
                            and source["metric"] == "cash_flow_net_income_input"
                            and source["statement"] == "cash_flow"))
                        or not source.get("raw") or not source.get("label") or not source.get("header_raw")
                        or event_hash(source) != key or not Decimal(source["value"]).is_finite()):
                    raise ReviewDenied("A required control input has invalid provenance")
                if not 1 <= source["page"] <= len(pdf):
                    raise ReviewDenied("A required source page is outside the PDF")
                bounds = pdf[source["page"] - 1].rect
                for name in ("bbox", "label_bbox", "header_bbox"):
                    rect = pymupdf.Rect(source[name])
                    if rect.is_empty or rect.is_infinite or not bounds.contains(rect):
                        raise ReviewDenied("A required source box is outside the PDF page")
    except (KeyError, TypeError, InvalidOperation) as exc:
        raise ReviewDenied("Malformed source evidence") from exc
    reconstructed = [Cell(**(cells[key] | {
        "value": Decimal(cells[key]["value"]),
        "confidence": Decimal(cells[key]["confidence"]) if cells[key]["confidence"] is not None else None,
    })) for key in inputs]
    if candidate["kind"] == "native_cell":
        from .financial_native_backfill import native_cells

        extracted = native_cells(data, cell["digest"], cell["issuer"], cell["document_id"],
                                 int(cell["period"][:4]))
        if not inputs <= {item.evidence_id for item in extracted}:
            raise ReviewDenied("Native source cells could not be reproduced from the authorized PDF")
    replayed = {row["rule"]: row for row in reconcile(reconstructed)}
    for rule, event in by_rule.items():
        original = event["payload"]
        current = replayed.get(rule)
        if (event_hash(original) != event["evidence_id"] or not current or current["result"] != "passed"
                or set(current["evidence"]) != set(original["evidence"])
                or candidate["kind"] == "native_cell" and any(
                    str(current[key]) != str(original.get(key)) for key in ("delta", "tolerance"))):
            raise ReviewDenied(f"Could not independently replay accounting control: {rule}")
    refs = sorted(inputs | {row["evidence_id"] for row in by_rule.values()}
                  | {row["evidence_id"] for row in packet["corroboration"]})
    if any(row["payload"].get("comparison") == "conflicts" for row in packet["corroboration"]):
        raise ReviewDenied("Conflicting corroboration must be resolved before approval")
    return refs


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS financial_review_decisions (
        revision TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, candidate_id TEXT NOT NULL UNIQUE,
        fact_key TEXT NOT NULL, previous_revision TEXT UNIQUE, payload TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS review_fact_key ON financial_review_decisions(fact_key)")
    append_only(db, "financial_review_decisions")


def decide(db_path, *, policy, principal, digest, candidate_id, decision, rationale,
           request_id, expected_revision=None, confirmed=()):
    if principal.role != "reviewer":
        raise ReviewDenied("Only a reviewer may record a decision")
    if decision not in {"approve", "reject", "needs_correction", "defer"} or not 16 <= len(rationale.strip()) <= 2000:
        raise ReviewDenied("A supported decision and a documented rationale are required")
    packet, data = bundle(db_path, digest, candidate_id, policy)
    if decision == "approve" and packet["candidate"]["kind"] not in CELL_KINDS:
        raise ReviewDenied("Candidate lacks the validated evidence packet required for approval")
    cell = packet["candidate"]["payload"]
    references = (approved_evidence(packet, data, confirmed) if decision == "approve" else
                  sorted({candidate_id} | {row["evidence_id"] for group in ("checks", "corroboration")
                                           for row in packet[group]}))
    fact_key = fact_identity(cell)
    action = dict(candidate_id=candidate_id, digest=digest, decision=decision, rationale=rationale.strip(),
                  reviewer=principal.sid, evidence=references, previous_revision=expected_revision, request_id=request_id)
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        setup(db)
        if decision == "defer":
            db.execute("""CREATE TABLE IF NOT EXISTS financial_review_deferrals (
                request_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, payload TEXT NOT NULL)""")
            append_only(db, "financial_review_deferrals")
            replay = db.execute("SELECT payload FROM financial_review_deferrals WHERE request_id=?", (request_id,)).fetchone()
            if replay:
                result = json.loads(replay[0])
                if any(result[k] != value for k, value in action.items()):
                    raise ReviewDenied("Request ID already used for a different decision")
                return result
            if db.execute("SELECT 1 FROM financial_review_decisions WHERE request_id=? OR candidate_id=?",
                          (request_id, candidate_id)).fetchone():
                raise ReviewDenied("Existing decision or request prevents deferral")
            result = action | {"decided_at": datetime.now(timezone.utc).isoformat(), "fact": cell,
                               "workflow_version": "02.4.3-deferral"}
            result["revision"] = hash_record(result)
            db.execute("INSERT INTO financial_review_deferrals VALUES (?,?,?)",
                       (request_id, candidate_id, encoded(result)))
            return result
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_deferrals'").fetchone() and db.execute(
                "SELECT 1 FROM financial_review_deferrals WHERE request_id=?", (request_id,)).fetchone():
            raise ReviewDenied("Request ID already used for a deferral")
        replay = db.execute("SELECT payload FROM financial_review_decisions WHERE request_id=?", (request_id,)).fetchone()
        if replay:
            result = json.loads(replay[0])
            if any(result[k] != value for k, value in action.items()):
                raise ReviewDenied("Request ID already used for a different decision")
            return result
        if db.execute("SELECT 1 FROM financial_review_decisions WHERE candidate_id=?", (candidate_id,)).fetchone():
            raise ReviewDenied("Candidate already decided. Submit new evidence for a correction.")
        head = db.execute("""SELECT revision FROM financial_review_decisions d
            WHERE fact_key=? AND NOT EXISTS (
                SELECT 1 FROM financial_review_decisions n WHERE n.previous_revision=d.revision
            )""", (fact_key,)).fetchone()
        if (head[0] if head else None) != expected_revision:
            raise ReviewDenied("Conflicting revision. Inspect current history before deciding.")
        result = action | {"decided_at": datetime.now(timezone.utc).isoformat(), "fact": cell,
                           "workflow_version": "02.4.3"}
        result["revision"] = hash_record(result)
        db.execute("INSERT INTO financial_review_decisions VALUES (?, ?, ?, ?, ?, ?)",
                   (result["revision"], request_id, candidate_id, fact_key, expected_revision, encoded(result)))
    return result


def review_state(history):
    """Derive the effective state exclusively from an append-only lineage."""
    if not history:
        return "PENDING_REVIEW"
    children = {row.get("previous_revision") for row in history}
    heads = [row for row in history if row.get("revision") not in children]
    if len(heads) != 1:
        raise ReviewDenied("Review history has conflicting heads")
    return {"approve": "APPROVED", "reject": "REJECTED",
            "needs_correction": "NEEDS_CORRECTION"}[heads[0]["decision"]]
