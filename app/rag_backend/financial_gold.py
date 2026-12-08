"""Reproducible exports of locally reviewed facts in an explicitly admitted corpus."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .financial_review import fact_identity, hash_record, review_state, source_pdf
from .financial_review_auth import ReviewDenied

SCHEMA = "bvmt-gold-1"


def build_gold(path, policy, principal, *, readonly=False):
    if principal.role != "administrator":
        raise ReviewDenied("Gold export requires an administrator")
    connection = Path(path).resolve().as_uri() + "?mode=ro" if readonly else path
    with closing(sqlite3.connect(connection, uri=readonly)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_decisions'").fetchone()
        rows = db.execute("""SELECT revision, payload FROM financial_review_decisions d
            WHERE NOT EXISTS (SELECT 1 FROM financial_review_decisions n WHERE n.previous_revision=d.revision)
            ORDER BY revision""").fetchall() if exists else []
    facts = []
    values = {}
    checked = set()
    for revision, payload in rows:
        event = json.loads(payload)
        if event.pop("revision") != revision or hash_record(event) != revision:
            raise ReviewDenied("Review revision integrity check failed")
        cell = event["fact"]
        digest = cell["digest"]
        source = policy["documents"].get(digest, {})
        if (event["decision"] != "approve" or event["candidate_id"] not in event["evidence"]
                or source.get("eligible_for_gold") is not True or source.get("synthetic") is not False
                or source.get("source_class") not in {"issuer_public", "licensed_bvmt"}):
            continue
        if digest not in checked:
            source_pdf(policy, digest, cell["issuer"])
            checked.add(digest)
        key = tuple(cell[name] for name in ("issuer", "period", "scope", "metric", "currency"))
        value = Decimal(cell["value"])
        if key in values and values[key] != value:
            raise ReviewDenied("Conflicting current reviews across documents")
        values[key] = value
        facts.append({name: cell.get(name) for name in (
            "issuer", "period", "statement", "scope", "metric", "value", "raw", "currency",
            "scale", "document_id", "digest", "page", "bbox", "label", "extraction_version")}
                     | {"validation_source": "authenticated_human_review",
                        "review_revision": revision, "reviewer_attestation": event["reviewer"],
                        "verification_date": event["decided_at"],
                        "publication_date": source.get("publication_date"),
                        "ingestion_date": source.get("ingestion_date"),
                        "candidate_id": event["candidate_id"]})
    content = {"schema": SCHEMA, "facts": sorted(facts, key=lambda fact: (
        fact["issuer"], fact["period"], fact["scope"], fact["metric"], fact["digest"], fact["review_revision"]))}
    return content | {"version": hash_record(content)}


def verify_gold(dataset):
    content = {key: dataset[key] for key in ("schema", "facts")}
    return dataset["schema"] == SCHEMA and dataset["version"] == hash_record(content)


def gold_statistics(dataset):
    facts = dataset["facts"]
    issuers = sorted({row["issuer"] for row in facts})
    years = sorted({str(row["period"])[:4] for row in facts})
    coverage = {issuer: {year: sum(1 for row in facts if row["issuer"] == issuer
                                   and str(row["period"]).startswith(year)) for year in years}
                for issuer in issuers}
    return {"dataset_version": dataset["version"], "verified_records": len(facts),
            "issuers": issuers, "years": years, "coverage": coverage,
            "point_in_time_eligible": sum(row.get("publication_date") is not None for row in facts),
            "unknown_publication_date": sum(row.get("publication_date") is None for row in facts)}


def point_in_time_gold(dataset):
    """Exclude facts whose historical availability cannot be independently established."""
    content = {"schema": SCHEMA, "facts": [row for row in dataset["facts"]
                                             if row.get("publication_date") is not None]}
    return content | {"version": hash_record(content)}


def write_release(dataset, output, *, exported_at=None):
    """Exclusively create an immutable data file and adjacent integrity manifest."""
    if not verify_gold(dataset):
        raise ReviewDenied("Refusing to release an invalid Gold dataset")
    output = Path(output)
    payload = (json.dumps(dataset, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")) + "\n").encode("utf-8")
    digest = sha256(payload).hexdigest()
    manifest = {"schema": "bvmt-gold-release-1", "dataset_version": dataset["version"],
                "sha256": digest, "record_count": len(dataset["facts"]),
                "exported_at": exported_at or datetime.now(timezone.utc).isoformat(),
                "file": output.name}
    manifest_path = output.with_name(output.name + ".manifest.json")
    try:
        with output.open("xb") as stream:
            stream.write(payload)
        with manifest_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")) + "\n")
    except BaseException:
        # Never overwrite an existing release. A partial new data file is intentionally
        # left visible for operator investigation rather than silently replaced.
        raise
    return manifest


def verify_release(dataset_path, manifest_path):
    data = Path(dataset_path).read_bytes()
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    dataset = json.loads(data)
    return (manifest.get("schema") == "bvmt-gold-release-1"
            and manifest.get("sha256") == sha256(data).hexdigest()
            and manifest.get("record_count") == len(dataset.get("facts", []))
            and manifest.get("dataset_version") == dataset.get("version")
            and verify_gold(dataset))


def build_review_dataset(path, state):
    """Build a deterministic non-training corpus for pending or rejected review work."""
    if state not in {"pending", "rejected"}:
        raise ReviewDenied("Review dataset state must be pending or rejected")
    with closing(sqlite3.connect(path)) as db:
        cells = db.execute("""SELECT evidence_id, payload FROM financial_evidence_events
                              WHERE kind='ocr_cell' OR (kind='native_cell'
                                AND json_extract(payload,'$.statement')='income_statement'
                                AND json_extract(payload,'$.metric') IN ('net_income','operating_income'))
                              ORDER BY evidence_id""").fetchall()
        decisions = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_review_decisions'").fetchone():
            for payload, in db.execute("SELECT payload FROM financial_review_decisions"):
                event = json.loads(payload)
                decisions.setdefault(event.get("fact_key") or fact_identity(event["fact"]), []).append(event)
    wanted = "PENDING_REVIEW" if state == "pending" else "REJECTED"
    facts = []
    for candidate_id, payload in cells:
        cell = json.loads(payload)
        current = review_state(decisions.get(fact_identity(cell), []))
        if current == wanted:
            facts.append({"candidate_id": candidate_id, "state": current, "issuer": cell.get("issuer"),
                          "period": cell.get("period"), "scope": cell.get("scope"),
                          "statement": cell.get("statement"), "metric": cell.get("metric"),
                          "raw": cell.get("raw"), "value": cell.get("value"),
                          "currency": cell.get("currency"), "scale": cell.get("scale"),
                          "digest": cell.get("digest"), "page": cell.get("page"),
                          "bbox": cell.get("bbox")})
    content = {"schema": f"bvmt-review-{state}-1", "facts": facts}
    return content | {"version": hash_record(content)}
