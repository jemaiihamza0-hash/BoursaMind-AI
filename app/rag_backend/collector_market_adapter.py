"""Validate and normalize local Collector Pro close exports."""
import argparse
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import LAKE_ROOT, STORAGE_ROOT
from .lake_feed import MAX_BYTES, MAX_ROWS, SCHEMA_VERSION
from .lake_models import MarketSession

ADAPTER_VERSION = "collector-pro-session-ndjson/1"
SHA256 = r"^[a-f0-9]{64}$"
RULES = {
    "seance": "session: exact ISO date",
    "data[].mnemo": "security_id: exact exchange symbol and effective date in pinned register",
    "data[].cloture": "close: positive Decimal on the attested raw traded-close basis",
    "registry": "currency, price_unit and instrument_type",
    "authorization": "retrieved_at and attested raw traded-close semantics",
    "unknown": "no publication date, volume, turnover, shares or distributions inferred",
}


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExportManifest(InputModel):
    export_id: str = Field(min_length=1, max_length=160)
    source_reference: str = Field(min_length=1, max_length=500)
    interpretation: Literal["raw_traded_close"]
    retrieved_at: AwareDatetime
    source_sha256: str = Field(pattern=SHA256)
    registry_sha256: str = Field(pattern=SHA256)

    @model_validator(mode="after")
    def check_references(self):
        if not all(value.strip() for value in (self.export_id, self.source_reference)):
            raise ValueError("Evidence references cannot be blank")
        return self


class ListedSecurity(InputModel):
    mnemo: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_.-]{0,31}$")
    issuer_id: str = Field(min_length=1)
    security_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
    bvmt_code: str = Field(min_length=1)
    isin: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    currency: Literal["TND"]
    instrument_type: Literal["equity", "index"]
    price_unit: Literal["TND_per_security", "index_points"]
    effective_from: date
    effective_to: date | None = None
    reference: str = Field(min_length=1)

    @model_validator(mode="after")
    def check_identity(self):
        if not all(value.strip() for value in (self.issuer_id, self.bvmt_code, self.reference)):
            raise ValueError("Missing identity evidence")
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("Invalid identity dates")
        if (self.instrument_type == "index") != (self.price_unit == "index_points"):
            raise ValueError("Incompatible pricing units")
        return self


class Register(InputModel):
    entries: list[ListedSecurity] = Field(min_length=1, max_length=10000)


def _digest(content):
    return sha256(content).hexdigest()


def _read(path, limit=MAX_BYTES):
    with Path(path).open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("input_size_limit")
    return content


def _pairs(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate_json_field")
    return result


def _nonfinite(_):
    raise ValueError("nonfinite_number")


def _load(content):
    return json.loads(content, parse_float=Decimal, object_pairs_hook=_pairs, parse_constant=_nonfinite)


def _date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("invalid_session_date")
    return parsed


def inspect_export(export, register_path, authorization_path, *, authorization_sha256, as_of):
    """Return a provenance record and a candidate only if the entire lot passes."""
    raw = _read(export)
    registry_raw = _read(register_path, 2 * 1024 * 1024)
    authorized_raw = _read(authorization_path, 65536)
    if _digest(authorized_raw) != authorization_sha256:
        raise ValueError("authorization_hash_mismatch")
    auth = ExportManifest.model_validate(_load(authorized_raw))
    if _digest(raw) != auth.source_sha256:
        raise ValueError("source_hash_mismatch")
    if _digest(registry_raw) != auth.registry_sha256:
        raise ValueError("registry_hash_mismatch")
    if auth.retrieved_at.date() > as_of or as_of > date.today():
        raise ValueError("invalid_as_of")
    register = Register.model_validate(_load(registry_raw))
    by_symbol = {}
    identities = {}
    for security in register.entries:
        by_symbol.setdefault(security.mnemo, []).append(security)
        for key in (("security", security.security_id), ("bvmt", security.bvmt_code), ("isin", security.isin)):
            if key[1] is not None:
                identities.setdefault(key, []).append(security)

    def active(row, day):
        return row.effective_from <= day and (row.effective_to is None or day <= row.effective_to)

    errors, records, origins = [], {}, {}
    positions = 0

    def quarantine(line, position, code, **details):
        errors.append({"line": line, "position": position, "code": code, **details})

    for line, content in enumerate(raw.splitlines(), 1):
        if line > MAX_ROWS:
            raise ValueError("source_line_limit")
        if not content.strip():
            continue
        try:
            session = _load(content)
            if not isinstance(session, dict) or set(session) != {"seance", "data"}:
                quarantine(line, None, "invalid_session_fields")
                continue
            day = _date(session["seance"])
        except (ValueError, TypeError, RecursionError):
            quarantine(line, None, "invalid_session")
            continue
        if day > auth.retrieved_at.date() or day > as_of:
            quarantine(line, None, "future_or_inconsistent_session")
            continue
        if not isinstance(session["data"], list) or not session["data"]:
            quarantine(line, None, "invalid_data")
            continue
        for position, item in enumerate(session["data"], 1):
            positions += 1
            if positions > MAX_ROWS:
                raise ValueError("source_row_limit")
            if not isinstance(item, dict):
                quarantine(line, position, "invalid_record")
                continue
            missing = {"mnemo", "cloture"} - item.keys()
            extra = item.keys() - {"mnemo", "cloture"}
            if missing or extra:
                quarantine(line, position, "record_fields", missing=sorted(missing), unsupported=sorted(extra))
                continue
            symbol = item["mnemo"]
            if not isinstance(symbol, str) or symbol not in by_symbol:
                quarantine(line, position, "unknown_mnemo")
                continue
            candidates = [row for row in by_symbol[symbol] if active(row, day)]
            if len(candidates) != 1:
                quarantine(line, position, "ambiguous_identity" if candidates else "no_effective_identity")
                continue
            security = candidates[0]
            if any(other != security and active(other, day)
                   for key in (("security", security.security_id), ("bvmt", security.bvmt_code), ("isin", security.isin))
                   for other in identities.get(key, ())):
                quarantine(line, position, "ambiguous_identity")
                continue
            close = item["cloture"]
            if (type(close) not in {int, Decimal} or not Decimal(close).is_finite()
                    or close <= 0 or abs(Decimal(close).adjusted()) > 30
                    or len(Decimal(close).as_tuple().digits) > 48):
                quarantine(line, position, "invalid_close")
                continue
            try:
                row = MarketSession(
                    security_id=security.security_id, session=day, status="traded",
                    close=Decimal(close),
                    currency=security.currency, instrument_type=security.instrument_type,
                    price_unit=security.price_unit, price_basis="raw", retrieved_at=auth.retrieved_at,
                    source_id=auth.export_id, source_sha256=auth.source_sha256,
                )
            except ValidationError:
                quarantine(line, position, "invalid_market_session")
                continue
            key = row.security_id, day
            entry = {"line": line, "position": position, "mnemo": symbol,
                     "identity": security.model_dump(mode="json")}
            if key in records and (records[key] != row or origins[key][0]["identity"] != entry["identity"]):
                quarantine(line, position, "conflicting_session",
                           previous={"line": origins[key][0]["line"], "position": origins[key][0]["position"]})
                continue
            records.setdefault(key, row)
            origins.setdefault(key, []).append(entry)

    if not records and not errors:
        quarantine(None, None, "empty_export")
    normalized = [
        {"record": records[key].model_dump(mode="json", exclude={"source_id", "source_sha256"}, exclude_none=True),
         "origins": origins[key]}
        for key in sorted(records)
    ]
    candidate = None if errors else "".join(
        json.dumps(item["record"], sort_keys=True, separators=(",", ":")) + "\n" for item in normalized
    ).encode("utf8")
    if candidate is not None and len(candidate) > MAX_BYTES:
        raise ValueError("candidate_size_limit")
    report = {
        "adapter_version": ADAPTER_VERSION, "feed_schema": SCHEMA_VERSION, "category": "market",
        "status": "quarantined" if errors else "candidate_not_approved", "as_of": as_of.isoformat(),
        "authorization_sha256": authorization_sha256, "provenance": auth.model_dump(mode="json"),
        "candidate_sha256": _digest(candidate) if candidate is not None else None,
        "rules": RULES, "record_count": len(records), "records": normalized, "quarantine": errors,
    }
    return report, candidate


def _report_bytes(report):
    return (json.dumps(report, sort_keys=True, ensure_ascii=True, indent=2) + "\n").encode("utf8")


def prepare(output, report, candidate):
    output = Path(output).resolve()
    protected = (LAKE_ROOT.resolve(), (STORAGE_ROOT / "releases").resolve())
    if any(output.is_relative_to(root) for root in protected) or output.exists():
        raise ValueError("invalid_candidate_destination")
    with TemporaryDirectory(prefix="collector-stage-", dir=output.parent) as temp:
        staging = Path(temp) / "lot"
        staging.mkdir()
        (staging / "report.json").write_bytes(_report_bytes(report))
        if candidate is not None:
            (staging / "candidate.jsonl").write_bytes(candidate)
        os.rename(staging, output)


def verify_candidate(folder, report, candidate):
    if candidate is None:
        raise ValueError("no_candidate_to_approve")
    folder = Path(folder)
    if (_read(folder / "report.json", len(_report_bytes(report))) != _report_bytes(report)
            or _read(folder / "candidate.jsonl") != candidate):
        raise ValueError("candidate_or_provenance_mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("preview", "prepare", "verify"))
    parser.add_argument("export", type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--authorization", required=True, type=Path)
    parser.add_argument("--authorization-sha256", required=True)
    parser.add_argument("--as-of", required=True, type=_date)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.operation != "preview" and args.output is None:
        parser.error("--output is required for prepare and verify")
    try:
        report, candidate = inspect_export(args.export, args.registry, args.authorization,
                                           authorization_sha256=args.authorization_sha256, as_of=args.as_of)
        if args.operation == "prepare":
            prepare(args.output, report, candidate)
        elif args.operation == "verify":
            verify_candidate(args.output, report, candidate)
        print(_report_bytes(report).decode("utf8"), end="")
    except (ValueError, OSError) as error:
        parser.exit(2, f"Adapter rejected the operation: {type(error).__name__}\n")
    return 0 if candidate is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
