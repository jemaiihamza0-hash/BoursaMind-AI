"""Copy of BoursaMind Platform app/schemas/boursamind_ai.py (contract v1 consumer models),
kept verbatim to test that this API stays compatible with what Platform validates."""
import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def decimal_string(value):
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
        raise ValueError("Expected an exact decimal string")
    return value


ExactDecimal = Annotated[Decimal, BeforeValidator(decimal_string), Field(allow_inf_nan=False)]
Scope = Literal["standalone", "consolidated"]
Proof = Literal["verified_calculation", "unverified_client_inputs"]


class GatewayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class RagRequest(GatewayModel):
    question: str = Field(min_length=1, max_length=4000)


class FinancialRequest(GatewayModel):
    company: str = Field(min_length=1, max_length=160)
    period: str = Field(default="FY2025", max_length=40)
    currency: str = Field(default="TND", max_length=8)
    revenue_current: float = Field(gt=0)
    revenue_previous: float = Field(gt=0)
    net_profit: float
    equity: float = Field(gt=0)
    debt: float = Field(ge=0)
    total_assets: float = Field(gt=0)
    total_liabilities: float | None = Field(default=None, ge=0)
    source_references: list[str] = Field(default_factory=list, max_length=20)


class RequestMetadata(GatewayModel):
    request_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    duration_ms: int | None = Field(default=None, ge=0)
    quota_consumed: bool | None = None


class TransportFailure(RequestMetadata):
    code: str
    http_status: int | None = None
    retry_after: str | None = None


class Source(GatewayModel):
    filename: str
    page: int | None
    bbox: tuple[Decimal, Decimal, Decimal, Decimal]
    method: str
    raw_cell: str
    document_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    market_reference: dict[str, str] | None = None


class Operand(GatewayModel):
    name: str
    unit: Literal["money", "shares", "money_per_share", "ratio", "market_price"]
    company: str
    scope: Scope
    fiscal_year: int
    period_start: date | None
    period_end: date
    currency: str | None
    scale: int = Field(gt=0)
    value: ExactDecimal
    status: Literal["VERIFIED", "REVIEW_REQUIRED", "REJECTED"]
    source: Source | None
    publication_date: date | None
    data_version: str
    security_id: str | None
    market_date: date | None
    coverage_complete: bool


class Calculation(GatewayModel):
    metric_id: str
    formula_version: int = Field(gt=0)
    status: Literal["available", "missing_input", "unverified_input", "conflicting_sources",
                    "incompatible_scope", "incompatible_period", "incompatible_currency",
                    "invalid_denominator", "insufficient_market_data", "invalid_input"]
    value: ExactDecimal | None
    unit: Literal["money", "percent", "multiple"]
    period: date
    scope: Scope
    operands: list[Operand]
    sources: list[Source]
    unavailable_reason: str | None
    evidence_status: Proof | None
    currency: str | None
    issuer: str
    formula: str

    @model_validator(mode="after")
    def check_result(self):
        if self.status == "available":
            if (self.value is None or self.evidence_status != "verified_calculation" or not self.sources
                    or not self.operands or self.unavailable_reason is not None
                    or any(row.status != "VERIFIED" or row.scope != self.scope
                           or row.company != self.issuer or row.source not in self.sources
                           for row in self.operands)):
                raise ValueError("Inconsistent verified result")
        elif self.value is not None or not self.unavailable_reason or self.evidence_status is not None:
            raise ValueError("Inconsistent refusal")
        return self


class RagResult(GatewayModel):
    answer: str
    model: str
    sources: list[dict[str, Any]]
    limitation: str
    status: Literal["available", "partial", "unavailable", "needs_clarification"] | None = None
    evidence_status: Literal["verified_calculation", "unavailable"] | None = None
    calculations: list[Calculation] | None = None
    limitations: list[str] | None = None


class RagResponse(RequestMetadata):
    evidence_status: Literal["verified_calculation", "unavailable", "ai_interpretation_of_document_excerpts"]
    result: RagResult | None

    @model_validator(mode="after")
    def check_proof(self):
        result = self.result
        if result is None:
            if self.evidence_status != "unavailable":
                raise ValueError("Missing RAG result")
            return self
        if self.evidence_status == "verified_calculation":
            if (result.evidence_status != self.evidence_status
                    or result.status not in {"available", "partial"}
                    or not any(x.status == "available" for x in result.calculations or ())):
                raise ValueError("Verified RAG result has no admitted calculation")
        elif (result.evidence_status not in {None, self.evidence_status}
              or any(x.status == "available" for x in result.calculations or ())):
            raise ValueError("Conflicting RAG proof")
        return self


class FinancialResult(GatewayModel):
    company: str
    period: str
    currency: str
    metrics: dict[str, Decimal]
    validation_warnings: list[str]
    source_references: list[str]
    calculation_status: Literal["deterministic"]


class FinancialResponse(RequestMetadata):
    evidence_status: Literal["unverified_client_inputs"]
    result: FinancialResult
