"""Operator-provisioned filing authority. Missing or inconsistent links confer no precedence."""
import json
import os
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class FilingCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: str
    period: date
    scope: Literal["standalone", "consolidated"]
    original: str = Field(pattern=r"^[a-f0-9]{64}$")
    replacement: str = Field(pattern=r"^[a-f0-9]{64}$")
    original_publication: date
    replacement_publication: date
    kind: Literal["correction", "restatement"]
    authority_reference: str = Field(min_length=1)


def authoritative_version(versions, request, records):
    eligible = {version.document_hash: version for version in versions if any(
        obs.status == "VERIFIED" and obs.period == request.period and obs.scope == request.scope
        and obs.company.upper() == request.company.upper() and obs.statement != "notes"
        for obs in version.observations)}
    matching = [item for item in records if (item.company.upper(), item.period, item.scope)
                == (request.company.upper(), request.period, request.scope)]
    if len(matching) != 1 or len(eligible) != 2:
        return None
    item = matching[0]
    if (item.original == item.replacement or set(eligible) != {item.original, item.replacement}
            or not request.period <= item.original_publication < item.replacement_publication
            or not item.authority_reference.strip()):
        return None
    # Only the replacement snapshot contributes inputs, including for prior-period arithmetic.
    return eligible[item.replacement]


def configured_corrections():
    configured = os.getenv("BOURSAMIND_FILING_AUTHORITY_FILE")
    if not configured:
        return []
    path = Path(configured)
    if not path.is_absolute():
        return []
    try:
        with path.open("rb") as file:
            data = json.loads(file.read(256 * 1024 + 1))
        if not isinstance(data, list):
            return []
        return [FilingCorrection.model_validate(item) for item in data]
    except (OSError, ValueError, ValidationError):
        return []
