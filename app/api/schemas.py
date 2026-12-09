"""Request and response models of the public API (contract v1)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Scope = Literal["standalone", "consolidated"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class FinancialInput(Strict):
    company: str = Field(min_length=1, max_length=160)
    period: str = Field(default="FY2025", max_length=40)
    currency: str = Field(default="TND", max_length=8)
    revenue_current: float = Field(gt=0, allow_inf_nan=False)
    revenue_previous: float = Field(gt=0, allow_inf_nan=False)
    net_profit: float = Field(allow_inf_nan=False)
    equity: float = Field(gt=0, allow_inf_nan=False)
    debt: float = Field(ge=0, allow_inf_nan=False)
    total_assets: float = Field(gt=0, allow_inf_nan=False)
    # Optional: total liabilities should not be confused with interest-bearing debt.
    total_liabilities: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    source_references: list[str] = Field(default_factory=list, max_length=20)


class FinancialResult(BaseModel):
    company: str
    period: str
    currency: str
    metrics: dict[str, float]
    validation_warnings: list[str]
    source_references: list[str]
    calculation_status: Literal["deterministic"] = "deterministic"


class RagQuery(Strict):
    """Contract v1 /api/v1/rag/query (BoursaMind Platform)."""
    question: str = Field(min_length=1, max_length=4000)


class Question(Strict):
    question: str = Field(min_length=3, max_length=4000)
    issuers: list[str] | None = Field(None, max_length=10,
                                      description="Issuer codes; default: issuers named in the question")
    years: list[int] | None = Field(None, max_length=10, description="Periods; default: years named in the question")
    limit: int = Field(6, ge=1, le=20)


class SearchRequest(Question):
    limit: int = Field(5, ge=1, le=20)
    prose: bool = Field(False, description="Favour narrative text over statement tables")


class ReportRequest(Strict):
    issuer: str = Field(min_length=1, max_length=40, description="Issuer code, e.g. BIAT, STB, SFBT")
    year: int = Field(ge=2000, le=2100)
    scope: Scope = "standalone"
