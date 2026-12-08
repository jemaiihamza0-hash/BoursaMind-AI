"""Point-in-time dataset contracts and leakage-resistant chronological evaluation."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import hashlib
import json
from typing import Literal, Protocol


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    source: str
    lookback_days: int

    def __post_init__(self):
        if self.lookback_days < 0:
            raise ValueError("Lookback must be nonnegative")


@dataclass(frozen=True)
class TargetSpec:
    task: Literal["direction", "return", "volatility", "drawdown", "regime", "liquidity_risk", "health_deterioration"]
    horizon_days: int

    def __post_init__(self):
        if self.horizon_days < 1:
            raise ValueError("Target horizon must be positive")


@dataclass(frozen=True)
class HistoricalRow:
    issuer: str
    as_of: date
    features_available_at: date
    label_end: date
    features: tuple[Decimal, ...]
    label: Decimal

    def __post_init__(self):
        if not self.features_available_at <= self.as_of < self.label_end:
            raise ValueError("Availability and label dates would cause leakage")
        if any(not value.is_finite() for value in (*self.features, self.label)):
            raise ValueError("Features and labels must be finite")


class FeatureCalculator(Protocol):
    def __call__(self, issuer: str, as_of: date, spec: FeatureSpec) -> Decimal: ...


class BaselineModel(Protocol):
    def fit(self, rows: list[HistoricalRow]) -> None: ...
    def predict(self, rows: list[tuple[Decimal, ...]]) -> list[Decimal]: ...


class ExperimentTracker(Protocol):
    def record(self, dataset_version: str, model_id: str, scores: dict[str, Decimal]) -> None: ...


@dataclass
class MeanBaseline:
    value: Decimal | None = None

    def fit(self, rows):
        if not rows:
            raise ValueError("Training rows are required")
        self.value = sum(row.label for row in rows) / len(rows)

    def predict(self, rows):
        if self.value is None:
            raise ValueError("Fit the baseline before prediction")
        return [self.value for _ in rows]


def dataset_version(rows, features, target, *, synthetic: bool):
    payload = {
        "schema": 1, "synthetic": synthetic, "features": [vars(spec) for spec in features],
        "target": vars(target), "rows": [vars(row) for row in sorted(
            rows, key=lambda r: (r.as_of, r.issuer, r.label_end, r.features, r.label))],
    }
    return hashlib.sha256(json.dumps(payload, default=str, sort_keys=True).encode()).hexdigest()


def chronological_split(rows, validation_start: date, test_start: date):
    if validation_start >= test_start:
        raise ValueError("Validation must precede test")
    ordered = sorted(rows, key=lambda row: (row.as_of, row.issuer))
    train = [row for row in ordered if row.as_of < validation_start and row.label_end < validation_start]
    validation = [row for row in ordered if validation_start <= row.as_of < test_start and row.label_end < test_start]
    test = [row for row in ordered if row.as_of >= test_start]
    return train, validation, test


def mean_absolute_error(actual, predicted):
    if not actual or len(actual) != len(predicted):
        raise ValueError("Comparable nonempty arrays are required")
    return sum(abs(a - b) for a, b in zip(actual, predicted)) / len(actual)
