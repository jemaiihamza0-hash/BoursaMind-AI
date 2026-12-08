"""Canonical input contract for approved market-data collectors."""
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class MarketSession(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    security_id: str = Field(min_length=1)
    session: date
    status: Literal["traded", "no_trade", "suspended", "unavailable"]
    currency: Literal["TND"] = "TND"
    open: Decimal | None = Field(default=None, gt=0)
    high: Decimal | None = Field(default=None, gt=0)
    low: Decimal | None = Field(default=None, gt=0)
    close: Decimal | None = Field(default=None, gt=0)
    adjusted_close: Decimal | None = Field(default=None, gt=0, exclude_if=lambda value: value is None)
    shares_outstanding: int | None = Field(default=None, gt=0, exclude_if=lambda value: value is None)
    share_count_basis: Literal["ordinary_at_close"] | None = Field(default=None, exclude_if=lambda value: value is None)
    previous_close: Decimal | None = Field(default=None, gt=0)
    volume: int | None = Field(default=None, ge=0)
    turnover: Decimal | None = Field(default=None, ge=0)
    price_unit: Literal["TND_per_security", "index_points"] = "TND_per_security"
    instrument_type: Literal["equity", "index"] = "equity"
    price_basis: Literal["raw", "adjusted", "unknown"] = "raw"
    volume_unit: Literal["securities"] = "securities"
    action_ids: tuple[str, ...] = ()
    source_id: str
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    retrieved_at: AwareDatetime
    published_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_session(self):
        if (self.instrument_type == "index") != (self.price_unit == "index_points"):
            raise ValueError("Index instrument requires index-point units")
        if self.instrument_type == "index" and (self.volume is not None or self.turnover is not None):
            raise ValueError("Index volume and turnover have no equity-unit interpretation")
        prices = [value for value in (self.open, self.high, self.low, self.close)
                  if value is not None]
        if self.status != "traded" and prices:
            raise ValueError("Session prices require traded status")
        if self.adjusted_close is not None and (
                self.close is None or self.price_basis != "raw" or not self.action_ids):
            raise ValueError("An adjusted close requires a raw close and action references")
        if (self.shares_outstanding is None) != (self.share_count_basis is None) or (
                self.shares_outstanding is not None and self.instrument_type != "equity"):
            raise ValueError("Share count requires a matching ordinary equity basis")
        if ((self.high is not None and any(price > self.high for price in prices))
                or (self.low is not None and any(price < self.low for price in prices))):
            raise ValueError("Prices exceed the reported range")
        if self.published_at and self.published_at > self.retrieved_at:
            raise ValueError("Publication occurs after retrieval")
        return self


class SourcedRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_id: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    retrieved_at: AwareDatetime
    published_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_timestamps(self):
        if self.published_at is not None and self.published_at > self.retrieved_at:
            raise ValueError("Publication occurs after retrieval")
        return self


class Security(SourcedRecord):
    security_id: str = Field(min_length=1)
    issuer_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    isin: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    effective_from: date
    effective_to: date | None = None
    sector: str | None = None
    taxonomy_version: str | None = None
    classification_verified: bool = False
    currency: Literal["TND"] | None = None
    ordinary_share_basis: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def check_effective_dates(self):
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("Security validity ends before it begins")
        return self


class CorporateAction(SourcedRecord):
    security_id: str = Field(min_length=1)
    action_id: str = Field(min_length=1)
    kind: Literal["dividend", "split", "reverse_split", "bonus", "rights_issue", "capital_increase",
                  "symbol_change", "suspension", "delisting"]
    effective_on: date | None = None
    ex_date: date | None = None
    paid_on: date | None = None
    distribution_type: Literal["ordinary", "extraordinary"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    announced_on: date | None = None
    methodology: Literal["new_shares_per_old_share", "cash_per_post_event_share"] | None = None
    verified: bool = False
    amount: Decimal | None = Field(default=None, ge=0)
    currency: Literal["TND"] | None = None
    ratio: Decimal | None = Field(default=None, gt=0)


class EconomicObservation(SourcedRecord):
    series_id: str = Field(min_length=1)
    period_end: date
    value: Decimal
    unit: str = Field(min_length=1)
