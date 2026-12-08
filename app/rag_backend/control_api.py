"""Bounded read-only administration queries over existing stores."""
from contextlib import closing
import json
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3

import httpx
import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from . import ollama_client
from .control_lake import resolve_lake
from .control_session import ROLES
from .financial_review import bundle
from .financial_review_api import _database, authorization
from .financial_review_auth import ReviewDenied

router = APIRouter(prefix="/admin/control")
read = Depends(authorization(ROLES))
ROOT = Path(__file__).resolve().parents[1]


def connection(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone() is not None


@router.get("/financial-calculation")
def financial_calculation(
    company: str, period: str, scope: str, metric_id: str,
    filing_period: str | None = None, method: str | None = None, auth=read,
):
    from datetime import date
    from app.config import DOCUMENT_DIR, LAKE_ROOT
    from .financial_authority import configured_corrections
    from .financial_contract_evidence import select_contract_evidence
    from .financial_models import FINANCIAL_INDICATORS, ReportRequest
    from .financial_store import FinancialStore
    from .market_valuation import MARKET_METRICS, configured_valuation_periods, market_valuation

    try:
        request = ReportRequest(company=company, period=date.fromisoformat(period), scope=scope)
        filing = date.fromisoformat(filing_period) if filing_period else None
        if metric_id not in FINANCIAL_INDICATORS or (metric_id not in MARKET_METRICS and (filing or method)):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Invalid accounting calculation request") from None
    try:
        if metric_id in MARKET_METRICS:
            return market_valuation(
                FinancialStore(_database(auth[0])), DOCUMENT_DIR, LAKE_ROOT,
                company=request.company, scope=request.scope, valuation_date=request.period,
                metric_id=metric_id, filing_period=filing, method=method,
                periods=configured_valuation_periods(), corrections=configured_corrections(),
            )
        return select_contract_evidence(
            FinancialStore(_database(auth[0])), DOCUMENT_DIR, company=request.company,
            period=request.period, scope=request.scope, metric_id=metric_id,
            corrections=configured_corrections(),
        )
    except sqlite3.Error:
        raise HTTPException(503, "Financial evidence unavailable") from None
    except ValueError:
        raise HTTPException(422, "Invalid valuation calculation request") from None


@router.get("/models")
async def models(auth=read):
    from .llm_release_policy import candidate_release

    items = None
    selected = ollama_client.MODEL
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            response = await client.get(f"{ollama_client.BASE}/api/tags")
            response.raise_for_status()
            models = response.json()["models"]
            release = candidate_release()
            if release and any((model.get("name"), model.get("digest")) == release for model in models):
                selected = release[0]
            items = [{"name": model.get("name"), "bytes": model.get("size"),
                      "family": model.get("details", {}).get("family"),
                      "quantization": model.get("details", {}).get("quantization_level")}
                     for model in models]
    except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
        pass
    return {"available": items is not None, "configured_chat_model": ollama_client.MODEL,
            "selected_chat_model": selected, "items": items}


@router.get("/environment")
def environment(auth=read):
    policy, _ = auth
    root, configuration = resolve_lake(policy)
    disk = None
    if root is not None:
        try:
            disk = shutil.disk_usage(root)._asdict()
        except OSError:
            pass
    with connection(_database(policy)) as db:
        result = {"pending": None, "rejected": None}
        if exists(db, "financial_evidence_events"):
            events = db.execute("SELECT count(*) FROM financial_evidence_events WHERE kind='ocr_cell'").fetchone()[0]
            if exists(db, "financial_review_decisions"):
                decided, rejected = db.execute("""SELECT count(*),
                    coalesce(sum(json_extract(payload,'$.decision')='reject'),0)
                    FROM financial_review_decisions d WHERE NOT EXISTS (
                        SELECT 1 FROM financial_review_decisions n WHERE n.previous_revision=d.revision)""").fetchone()
                # The existing review queue applies decisions across a fact lineage.
                result.update(pending=None if decided else events, rejected=rejected)
            else:
                result.update(pending=events, rejected=0)
    return result | {"disk": disk, "lake_configured": root is not None,
                     "configuration_status": configuration, "review_configured": True}


@router.get("/observations")
def observations(auth=read, issuer: str = Query("", max_length=32),
                 year: str = Query("", pattern=r"^(?:[0-9]{4})?$"),
                 scope: str = Query("", max_length=32), statement: str = Query("", max_length=32),
                 status: str = Query("", max_length=32), source: str = Query("", max_length=160),
                 sort: str = Query("source", pattern="^(source|issuer|period)$"),
                 offset: int = Query(0, ge=0, le=100000)):
    order = {"source": "d.rowid", "issuer": "d.company", "period": "json_extract(j.value,'$.period') DESC"}[sort]
    with connection(_database(auth[0])) as db:
        rows = db.execute(f"""SELECT j.value FROM financial_documents d,
            json_each(d.payload,'$.observations') j
            WHERE (?='' OR d.company=?)
              AND (?='' OR substr(json_extract(j.value,'$.period'),1,4)=?)
              AND (?='' OR json_extract(j.value,'$.scope')=?)
              AND (?='' OR json_extract(j.value,'$.statement')=?)
              AND (?='' OR json_extract(j.value,'$.status')=?)
              AND (?='' OR json_extract(j.value,'$.source.filename')=?)
            ORDER BY {order}, d.rowid, j.key LIMIT 26 OFFSET ?""",
            (issuer, issuer.upper(), year, year, scope, scope, statement, statement, status,
             status, source, source, offset)).fetchall() if exists(db, "financial_documents") else []
    return {"items": [json.loads(row[0]) for row in rows[:25]], "more": len(rows) > 25}


@router.get("/coverage")
def coverage(auth=read):
    with connection(_database(auth[0])) as db:
        rows = db.execute("""SELECT d.company, count(*),
            sum(json_extract(j.value,'$.status')='VERIFIED')
            FROM financial_documents d,json_each(d.payload,'$.observations') j
            GROUP BY d.company ORDER BY count(*) DESC,d.company LIMIT 100""").fetchall() if exists(
                db, "financial_documents") else []
    return {"items": [{"issuer": issuer, "observations": count, "native_verified": verified}
                      for issuer, count, verified in rows]}


@router.get("/imports")
def imports(auth=read, offset: int = Query(0, ge=0, le=100000)):
    root, configuration = resolve_lake(auth[0])
    if root is None:
        return {"items": [], "more": False, "configuration_status": configuration}
    with connection(root / "catalog.sqlite") as db:
        rows = db.execute("""SELECT source, filename, digest, bytes, retrieved_at, status
            FROM imports ORDER BY retrieved_at DESC, source, digest LIMIT 26 OFFSET ?""", (offset,)).fetchall()
    columns = ("source", "filename", "checkpoint", "bytes", "retrieved_at", "status")
    return {"items": [dict(zip(columns, row)) for row in rows[:25]], "more": len(rows) > 25,
            "configuration_status": configuration}


@router.get("/sources")
def sources(auth=read, offset: int = Query(0, ge=0, le=10000)):
    root, configuration = resolve_lake(auth[0])
    if root is None:
        return {"items": [], "more": False, "configuration_status": configuration}
    catalog = root / "catalog.sqlite"
    with connection(catalog) as db:
        rows = db.execute("""SELECT id, metadata,
            (SELECT count(*) FROM imports i WHERE i.source=s.id),
            (SELECT max(retrieved_at) FROM imports i WHERE i.source=s.id)
            FROM sources s ORDER BY id LIMIT 26 OFFSET ?""", (offset,)).fetchall()
    keys = ("provider", "category", "status", "license", "commercial_allowed", "training_allowed",
            "redistribution_allowed", "access_method")
    return {"items": [{"id": key, "imports": count, "last_import": stamp}
                      | {k: json.loads(raw).get(k) for k in keys}
                      for key, raw, count, stamp in rows[:25]], "more": len(rows) > 25,
            "configuration_status": configuration}


@router.get("/feed-imports")
def feed_imports(auth=read, offset: int = Query(0, ge=0, le=100000)):
    root, configuration = resolve_lake(auth[0])
    rows = []
    if root is not None:
        try:
            with connection(root / "catalog.sqlite") as db:
                if exists(db, "feed_import_events"):
                    rows = db.execute("""SELECT source,digest,category,schema_version,status,detail,recorded_at
                        FROM feed_import_events ORDER BY id DESC LIMIT 26 OFFSET ?""", (offset,)).fetchall()
        except sqlite3.Error:
            raise HTTPException(503, "Feed import history unavailable") from None
    columns = ("source", "checkpoint", "category", "schema_version", "status", "detail", "recorded_at")
    return {"items": [dict(zip(columns, row)) for row in rows[:25]], "more": len(rows) > 25,
            "configuration_status": configuration}


@router.get("/audit")
def audit(auth=Depends(authorization({"administrator"})), offset: int = Query(0, ge=0, le=100000)):
    with connection(_database(auth[0])) as db:
        rows = db.execute("""SELECT payload FROM financial_review_decisions
                          ORDER BY rowid DESC LIMIT 26 OFFSET ?""", (offset,)).fetchall() if exists(
                              db, "financial_review_decisions") else []
    return {"items": [{k: event.get(k) for k in ("revision", "reviewer", "decision", "decided_at", "candidate_id")}
                      for (payload,) in rows[:25] for event in [json.loads(payload)]], "more": len(rows) > 25}


@router.get("/evaluation/{report}")
def evaluation(report: str, auth=read):
    allowed = {"lake": "DATA_LAKE_EXPANSION.md", "review": "MISSION7_TEST_RESULTS.md",
               "ocr": "BVMT_RECONCILIATION_RESULTS.md", "control": "MISSION8_TEST_RESULTS.md"}
    if report not in allowed:
        raise HTTPException(404, "Unknown evaluation report")
    path = ROOT / "evaluation" / allowed[report]
    if not path.is_file():
        raise HTTPException(404, "Evaluation artifact unavailable")
    with path.open("r", encoding="utf-8") as file:
        return {"text": file.read(32768),
                "artifact_modified_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}


@router.get("/page/{digest}/{candidate}")
def evidence_page(digest: str, candidate: str, auth=read,
                  page: int = Query(ge=1, le=10000)):
    try:
        packet, data = bundle(_database(auth[0]), digest, candidate, auth[0])
        cells = [event["payload"] for group in ("source_cells", "corroboration")
                 for event in packet[group] if event["payload"]["page"] == page]
        if not cells:
            raise ReviewDenied("Page is outside this evidence packet")
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            view = pdf[page - 1]
            if view.rect.width > 1500 or view.rect.height > 1500:
                raise ReviewDenied("Page exceeds preview geometry limit")
            for cell in cells:
                if cell.get("bbox"):
                    view.draw_rect(pymupdf.Rect(cell["bbox"]), color=(1, 0.3, 0), width=1)
            return Response(view.get_pixmap(dpi=110).tobytes("png"), media_type="image/png",
                            headers={"Cache-Control": "no-store"})
    except (ReviewDenied, OSError, ValueError, IndexError) as exc:
        raise HTTPException(404, "Evidence preview unavailable") from exc
