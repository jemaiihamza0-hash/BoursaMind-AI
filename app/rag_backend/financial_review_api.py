"""Authenticated, fail-closed HTTP facade for human financial review."""
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .financial_gold import build_gold, gold_statistics
from .financial_review import CELL_KINDS, bundle, decide, fact_identity, review_state
from .financial_review_auth import (Principal, ReviewDenied, authenticate_bearer,
                                    load_http_policy)
from .control_session import COOKIE, browser_identity

router = APIRouter(prefix="/admin/financial", tags=["Financial review administration"])
_attempts = defaultdict(deque)
_attempt_lock = threading.Lock()


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    candidate_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: str = Field(pattern=r"^(approve|reject|needs_correction|defer)$")
    rationale: str = Field(min_length=16, max_length=2000)
    request_id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[A-Za-z0-9_-]{16,80}$")
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirmed_evidence_ids: list[str] = Field(default_factory=list, max_length=200)
    confirm_value_and_context: bool = False


def _deny(exc, status=403):
    raise HTTPException(status, detail={"code": "REVIEW_ACCESS_DENIED", "message": str(exc)}) from exc


def authorization(required):
    def dependency(request: Request, authorization: str | None = Header(default=None)):
        try:
            if authorization is None and COOKIE in request.cookies:
                return browser_identity(request, required)
            if not authorization or not authorization.startswith("Bearer "):
                raise ReviewDenied("Invalid or missing review credential")
            policy = load_http_policy()
            principal = authenticate_bearer(policy, authorization[7:], required)
            return policy, principal
        except ReviewDenied as exc:
            _deny(exc, 401 if not authorization else 403)
    return dependency


def _rate_limit(request: Request, principal: Principal):
    now = time.monotonic()
    key = (principal.subject, request.client.host if request.client else "local")
    with _attempt_lock:
        queue = _attempts[key]
        while queue and queue[0] < now - 60:
            queue.popleft()
        if len(queue) >= 20:
            raise HTTPException(429, detail={"code": "REVIEW_RATE_LIMITED",
                                             "message": "Too many review operations"})
        queue.append(now)


def _database(policy):
    path = Path(policy["database"])
    if not path.is_file():
        raise HTTPException(503, detail={"code": "REVIEW_STORE_UNAVAILABLE",
                                         "message": "Review database is unavailable"})
    return path


def _queue(path, limit, offset, state, issuer="", metric=""):
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_evidence_events'").fetchone():
            return [], False
        decision = "NULL"
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_decisions'").fetchone():
            db.create_function("review_fact_key", 1, lambda payload: fact_identity(json.loads(payload)),
                               deterministic=True)
            decision = """(SELECT json_extract(d.payload,'$.decision') FROM financial_review_decisions d
                WHERE d.fact_key=review_fact_key(e.payload) AND NOT EXISTS (
                    SELECT 1 FROM financial_review_decisions n WHERE n.previous_revision=d.revision))"""
        rows = db.execute(f"""SELECT * FROM (
            SELECT evidence_id, payload, recorded_at, CASE {decision}
                WHEN 'approve' THEN 'APPROVED' WHEN 'reject' THEN 'REJECTED'
                WHEN 'needs_correction' THEN 'NEEDS_CORRECTION' ELSE 'PENDING_REVIEW' END AS state
            FROM financial_evidence_events e WHERE (kind='ocr_cell' OR (
              kind='native_cell' AND json_extract(e.payload,'$.statement')='income_statement'
              AND json_extract(e.payload,'$.metric') IN ('net_income','operating_income')))
              AND (?='' OR json_extract(e.payload,'$.issuer')=?)
              AND (?='' OR json_extract(e.payload,'$.metric')=?))
            WHERE (? IS NULL OR state=?) ORDER BY recorded_at, evidence_id LIMIT ? OFFSET ?""",
                          (issuer, issuer.upper(), metric, metric, state, state, limit + 1, offset)).fetchall()
    result = []
    for evidence_id, payload, recorded_at, current_state in rows[:limit]:
        cell = json.loads(payload)
        result.append({"candidate_id": evidence_id, "issuer_id": cell.get("issuer"),
                       "document_sha256": cell.get("digest"), "metric": cell.get("metric"),
                       "reporting_period": cell.get("period"), "scope": cell.get("scope"),
                       "statement_type": cell.get("statement"), "physical_page": cell.get("page"),
                       "raw_value": cell.get("raw"), "exact_value": cell.get("value"),
                       "currency": cell.get("currency"), "scale": cell.get("scale"),
                       "extraction_method": ("native" if cell.get("method") == "pymupdf_native_v1" else "ocr"),
                       "recorded_at": recorded_at,
                       "state": current_state})
    return result, len(rows) > limit


@router.get("/reviews")
def list_reviews(state: str | None = Query(default="PENDING_REVIEW"), limit: int = Query(50, ge=1, le=200),
                 offset: int = Query(0, ge=0), issuer: str = Query("", max_length=32),
                 metric: str = Query("", max_length=64), auth=Depends(authorization(
                     {"observer", "reviewer", "administrator"}))):
    policy, _ = auth
    rows, more = _queue(_database(policy), limit, offset, state, issuer, metric)
    return {"items": rows, "more": more, "limit": limit, "offset": offset}


@router.get("/reviews/{digest}/{candidate_id}")
def review_detail(digest: str, candidate_id: str, auth=Depends(authorization(
        {"observer", "reviewer", "administrator"}))):
    policy, principal = auth
    try:
        packet, _ = bundle(_database(policy), digest, candidate_id, policy)
        if packet["candidate"]["kind"] not in CELL_KINDS and principal.role != "reviewer":
            raise ReviewDenied("Scaling packages require reviewer access")
    except ReviewDenied as exc:
        _deny(exc)
    packet["state"] = review_state(packet["decision_history"])
    return packet


@router.get("/reviews/{digest}/{candidate_id}/history")
def decision_history(digest: str, candidate_id: str, auth=Depends(authorization(
        {"observer", "reviewer", "administrator"}))):
    policy, principal = auth
    try:
        packet, _ = bundle(_database(policy), digest, candidate_id, policy)
        if packet["candidate"]["kind"] not in CELL_KINDS and principal.role != "reviewer":
            raise ReviewDenied("Scaling packages require reviewer access")
    except ReviewDenied as exc:
        _deny(exc)
    return {"state": review_state(packet["decision_history"]),
            "history": packet["decision_history"], "deferrals": packet.get("deferral_history", [])}


@router.post("/reviews/decisions", status_code=201)
def submit_decision(body: DecisionRequest, request: Request,
                    auth=Depends(authorization({"reviewer"}))):
    policy, principal = auth
    _rate_limit(request, principal)
    if body.decision == "approve" and not body.confirm_value_and_context:
        raise HTTPException(422, detail={"code": "EXPLICIT_CONFIRMATION_REQUIRED",
                                         "message": "Approval requires explicit value and context confirmation"})
    try:
        return decide(_database(policy), policy=policy, principal=principal, digest=body.digest,
                      candidate_id=body.candidate_id, decision=body.decision,
                      rationale=body.rationale, request_id=body.request_id,
                      expected_revision=body.expected_revision,
                      confirmed=body.confirmed_evidence_ids)
    except ReviewDenied as exc:
        raise HTTPException(409, detail={"code": "REVIEW_DECISION_REJECTED",
                                         "message": str(exc)}) from exc


@router.get("/scaling/review-packages")
def scaling_packages(request: Request, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100),
                     auth=Depends(authorization({"reviewer"}))):
    from .financial_scaling_review import packages

    policy, principal = auth
    _rate_limit(request, principal)
    try:
        items = packages(policy)
    except (ReviewDenied, OSError, ValueError, KeyError) as exc:
        raise HTTPException(403, "Scaling evidence unavailable") from exc
    return {"total": len(items), "items": items[offset:offset+limit]}


@router.get("/gold/statistics")
def dataset_statistics(auth=Depends(authorization({"observer", "reviewer", "administrator"}))):
    policy, principal = auth
    # Statistics do not export data; use an administrator view internally when configured.
    dataset = build_gold(_database(policy), policy, Principal(principal.subject, "administrator"))
    permitted = [row for row in dataset["facts"]
                 if policy["documents"].get(row["digest"], {}).get("training_allowed") is True]
    return gold_statistics(dataset) | {
        "explicit_training_permission": len(permitted),
        "disclosure_and_training_permission": sum(bool(row.get("publication_date")) for row in permitted),
    }


@router.get("/gold/releases")
def releases(auth=Depends(authorization({"observer", "reviewer", "administrator"}))):
    policy, _ = auth
    root = Path(policy.get("release_directory", ""))
    if not root.is_absolute() or not root.is_dir():
        return {"items": []}
    items = []
    for path in sorted(root.glob("*.manifest.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            items.append({key: item.get(key) for key in ("dataset_version", "sha256", "record_count",
                                                          "exported_at")})
        except (OSError, json.JSONDecodeError):
            continue
    return {"items": items}


@router.get("/lake/statistics")
def lake_statistics(auth=Depends(authorization({"observer", "reviewer", "administrator"}))):
    from .data_lake import Lake
    from .control_lake import resolve_lake

    policy, _ = auth
    root, status = resolve_lake(policy)
    if root is None:
        return {"configured": False, "configuration_status": status}
    return Lake(root).statistics() | {"configuration_status": status}


@router.get("/lake/bvmt/diagnostics")
def bvmt_diagnostics(request: Request,
                     family: str = Query(pattern="^(indices|fund_nav|financial_geometry|block_activity)$"),
                     entity: str = Query(min_length=1, max_length=160),
                     limit: int = Query(20, ge=1, le=50),
                     auth=Depends(authorization({"reviewer", "administrator"}))):
    from .bvmt_quality import diagnostic_rows
    from .control_lake import resolve_lake

    policy, principal = auth
    _rate_limit(request, principal)
    root, _ = resolve_lake(policy)
    if root is None:
        raise HTTPException(503, "Lake unavailable")
    approved = {checksum for checksum, source in policy.get("documents", {}).items()
                if isinstance(source, dict) and source.get("diagnostic_retrieval_allowed") is True}
    if not approved:
        raise HTTPException(403, "No source is authorized for diagnostic retrieval")
    try:
        items = diagnostic_rows(root, family, entity, limit, approved=approved)
    except sqlite3.Error as exc:
        raise HTTPException(503, "BVMT diagnostic evidence unavailable") from exc
    return {"status": "unverified", "purpose": "human_review", "items": items}


@router.get("/lake/bvmt/review-queue")
def bvmt_review_queue(request: Request, limit: int = Query(30, ge=1, le=100),
                      auth=Depends(authorization({"reviewer", "administrator"}))):
    from .bvmt_review_queue import queue
    from .control_lake import resolve_lake

    policy, principal = auth
    _rate_limit(request, principal)
    root, _ = resolve_lake(policy)
    if root is None:
        raise HTTPException(503, "Lake unavailable")
    approved = {checksum for checksum, source in policy.get("documents", {}).items()
                if isinstance(source, dict) and source.get("diagnostic_retrieval_allowed") is True}
    if not approved:
        raise HTTPException(403, "No source is authorized for diagnostic retrieval")
    try:
        items = queue(root, approved=approved, limit=limit)
    except sqlite3.Error as exc:
        raise HTTPException(503, "BVMT review queue unavailable") from exc
    return {"status": "unverified", "purpose": "human_review", "items": items}
