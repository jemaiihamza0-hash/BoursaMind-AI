from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

class FinancialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: str = Field(min_length=1, max_length=160)
    period: str = Field(default="FY2025", max_length=40)
    currency: str = Field(default="TND", max_length=8)
    revenue_current: float = Field(gt=0)
    revenue_previous: float = Field(gt=0)
    net_profit: float
    equity: float = Field(gt=0)
    debt: float = Field(ge=0)
    total_assets: float = Field(gt=0)
    # Optional: total liabilities should not be confused with interest-bearing debt.
    total_liabilities: float | None = Field(default=None, ge=0)
    source_references: list[str] = Field(default_factory=list, max_length=20)

class FinancialResult(BaseModel):
    company: str
    period: str
    currency: str
    metrics: dict[str, float]
    validation_warnings: list[str]
    source_references: list[str]
    calculation_status: Literal["deterministic"] = "deterministic"

class SWOTItem(BaseModel):
    claim: str
    evidence_type: Literal["verified_calculation", "unverified_client_inputs", "hypothesis"]
    evidence: str

class SWOTResult(BaseModel):
    company: str
    metrics: dict[str, float]
    strengths: list[SWOTItem]
    weaknesses: list[SWOTItem]
    opportunities: list[SWOTItem]
    threats: list[SWOTItem]
    limitations: list[str]
    model: str
    source_references: list[str]

class ChatInput(BaseModel):
    question: str = Field(min_length=1, max_length=4000)

class ChatResult(BaseModel):
    answer: str
    model: str
    limitation: str

class RAGAnswer(BaseModel):
    answer: str
    model: str
    sources: list[dict]
    limitation: str
    status: Literal["available", "partial", "unavailable", "needs_clarification"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    evidence_status: Literal["verified_calculation", "unavailable"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    calculations: list[dict] | None = Field(default=None, exclude_if=lambda value: value is None)
    limitations: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)
