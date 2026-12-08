"""Read-only, point-in-time market research and chronological evaluation."""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal
from math import exp
from statistics import stdev
from typing import Literal

from .market_analytics import series
from .market_reasoning import admitted_actions, admitted_rows
from .ml_foundation import (FeatureSpec, HistoricalRow, MeanBaseline, TargetSpec,
                            dataset_version, mean_absolute_error)

FEATURES = (
    FeatureSpec("last_return", "raw_close", 0),
    FeatureSpec("window_return", "raw_close", 0),
    FeatureSpec("window_volatility", "raw_close", 0),
    FeatureSpec("close_to_average", "raw_close", 0),
    FeatureSpec("drawdown", "raw_close", 0),
    FeatureSpec("relative_volume", "raw_volume_or_missing", 0),
    FeatureSpec("volume_unknown", "raw_volume_or_missing", 0),
)


@dataclass(frozen=True)
class TimedValue:
    period: date
    available: datetime
    value: Decimal

    def __post_init__(self):
        if self.available.utcoffset() is None or not self.value.is_finite():
            raise ValueError("invalid_timed_value")


def as_of_value(records, at):
    eligible = [item for item in records if item.period <= at.date() and item.available <= at]
    if not eligible:
        return None
    key = max((item.period, item.available) for item in eligible)
    latest = [item for item in eligible if (item.period, item.available) == key]
    if len({item.value for item in latest}) != 1:
        raise ValueError("ambiguous_asof_revision")
    return latest[0]


@dataclass(frozen=True)
class ResearchRow(HistoricalRow):
    cutoff: datetime
    label_available: datetime
    observations: tuple[tuple[str, str, str, str], ...]


def availability(row):
    if row.published_at is None:
        return None
    return max(row.published_at, row.retrieved_at)


def portfolio_variance(returns, weights, cutoff):
    """Sample variance of aligned returns known by the supplied prediction cutoff.

    Each return is keyed by its trading interval end and carries its availability time.
    Missing or late legs invalidate the portfolio window rather than implying zero return.
    """
    if (not weights or set(returns) != set(weights) or sum(weights.values()) != Decimal(1)
            or any(not weight.is_finite() or weight < 0 for weight in weights.values())
            or cutoff.tzinfo is None):
        raise ValueError("invalid_portfolio_inputs")
    periods = set(next(iter(returns.values())))
    if len(periods) < 2 or any(set(series) != periods for series in returns.values()):
        raise ValueError("portfolio_sessions_are_not_aligned")
    values = []
    for day in sorted(periods):
        legs = [(weights[symbol], *returns[symbol][day]) for symbol in weights]
        if any(known.tzinfo is None or known > cutoff or day > cutoff.date() or not value.is_finite()
               for _, value, known in legs):
            raise ValueError("portfolio_observation_not_available")
        values.append(sum((weight * value for weight, value, _ in legs), Decimal(0)))
    mean = sum(values, Decimal(0)) / len(values)
    return sum(((value - mean) ** 2 for value in values), Decimal(0)) / (len(values) - 1)


def feature_rows(rows, calendar, *, horizon=1, lookback=5, action_dates=(), task="return"):
    if horizon not in (1, 5, 20) or lookback < 2 or task not in ("return", "direction", "volatility", "drawdown", "regime"):
        raise ValueError("unsupported_research_configuration")
    if task in {"volatility", "regime"} and horizon < 5:
        raise ValueError("volatility_target_requires_multiple_sessions")
    days = sorted(set(calendar))
    if len(days) != len(calendar) or not days:
        raise ValueError("invalid_calendar")
    by_day = {item.session: item for item in series(rows)}
    if set(by_day) - set(days):
        raise ValueError("off_calendar_observation")
    blocked = set(action_dates)
    result = []
    for i in range(lookback, len(days) - horizon):
        selected = days[i-lookback:i+horizon+1]
        if blocked.intersection(selected[1:]):
            continue
        window = [by_day.get(day) for day in selected]
        if any(row is None or row.close is None or row.price_basis != "raw"
               or row.instrument_type != "equity" or row.action_ids or availability(row) is None
               for row in window):
            continue
        past, future = window[:lookback+1], window[lookback+1:]
        now = past[-1]
        cutoff = datetime.combine(now.session, time.max, timezone.utc)
        known = max(availability(row) for row in past)
        label_available = max(availability(row) for row in future)
        if known > cutoff or label_available <= cutoff:
            continue
        if any(availability(row).astimezone(timezone.utc).date() < row.session for row in window):
            continue
        prices = [item.close for item in past]
        returns = [b / a - 1 for a, b in zip(prices, prices[1:])]
        volumes = [item.volume for item in past[:-1]]
        has_volume = now.volume is not None and all(item is not None for item in volumes) and sum(volumes) > 0
        relative_volume = Decimal(now.volume * len(volumes)) / sum(volumes) if has_volume else Decimal(0)
        label = future[-1].close / now.close - 1
        if task == "direction":
            label = Decimal(label > 0)
        elif task in {"volatility", "regime", "drawdown"}:
            levels = [now.close, *(item.close for item in future)]
            if task == "drawdown":
                peak = levels[0]
                label = Decimal(0)
                for level in levels:
                    peak = max(peak, level)
                    label = max(label, 1 - level / peak)
            else:
                label = stdev([b / a - 1 for a, b in zip(levels, levels[1:])])
                if task == "regime":
                    # Define an expansion regime as more than 10% above trailing volatility.
                    label = Decimal(label > stdev(returns) * Decimal("1.10"))
        result.append(ResearchRow(now.security_id, now.session, known.astimezone(timezone.utc).date(),
                                  future[-1].session, (returns[-1], prices[-1] / prices[0] - 1,
                                  stdev(returns), prices[-1] * len(prices) / sum(prices),
                                  prices[-1] / max(prices) - 1, relative_volume, Decimal(not has_volume)),
                                  label, cutoff, label_available,
                                  tuple((row.source_id, row.source_sha256, row.session.isoformat(),
                                         availability(row).isoformat()) for row in window)))
    return result


@dataclass(frozen=True)
class ResearchDataset:
    security: str
    horizon: int
    lookback: int
    task: Literal["return", "direction", "volatility", "drawdown", "regime"]
    rows: tuple[ResearchRow, ...]
    synthetic: bool
    action_sha256: str
    calendar: tuple[date, ...]

    @property
    def version(self):
        # The configuration and action/calendar attestations are part of the content identity.
        specs = (*FEATURES, FeatureSpec("calendar_and_action_attestation",
                 self.action_sha256 + ":" + ",".join(day.isoformat() for day in self.calendar), self.lookback))
        return dataset_version(self.rows, specs, TargetSpec(self.task, self.horizon), synthetic=self.synthetic)


def build_dataset(root, security, year=None, *, horizon=1, lookback=5, task="return", synthetic_fixture=False):
    rows, calendar = admitted_rows(root, security, year, synthetic_fixture=synthetic_fixture,
                                   training=not synthetic_fixture)
    if not rows:
        raise ValueError("no_training_authorized_market_history")
    start, end = min(row.session for row in rows), max(row.session for row in rows)
    actions, coverage = admitted_actions(root, security, start, end, synthetic_fixture=synthetic_fixture,
                                         training=not synthetic_fixture)
    if not coverage.get("dividends_complete") or any(not action.verified for action in actions):
        raise ValueError("incomplete_verified_action_coverage")
    output = feature_rows(rows, calendar, horizon=horizon, lookback=lookback,
                          action_dates=[item.ex_date for item in actions], task=task)
    if not output:
        raise ValueError("no_temporally_eligible_rows")
    return ResearchDataset(security, horizon, lookback, task, tuple(output),
                           synthetic_fixture, coverage["sha256"], tuple(calendar))


def train_ridge(rows, penalty=Decimal(1)):
    if not rows or penalty <= 0:
        raise ValueError("invalid_ridge_training")
    width = len(FEATURES)
    if any(len(row.features) != width for row in rows):
        raise ValueError("invalid_feature_schema")
    centers = [sum(row.features[j] for row in rows) / len(rows) for j in range(width)]
    scales = [stdev([row.features[j] for row in rows]) if len(rows) > 1 else Decimal(1)
              for j in range(width)]
    scales = [value or Decimal(1) for value in scales]
    mean = MeanBaseline()
    mean.fit(rows)
    x = [[(value - center) / scale for value, center, scale in zip(row.features, centers, scales, strict=True)]
         for row in rows]
    matrix = [[sum(item[i] * item[j] for item in x) + (penalty if i == j else 0)
               for j in range(width)] + [sum(item[i] * (row.label - mean.value)
                                            for item, row in zip(x, rows, strict=True))]
              for i in range(width)]
    for i in range(width):
        pivot = matrix[i][i]
        matrix[i] = [value / pivot for value in matrix[i]]
        for j in range(width):
            if i != j:
                factor = matrix[j][i]
                matrix[j] = [a - factor * b for a, b in zip(matrix[j], matrix[i], strict=True)]
    return {"intercept": mean.value, "centers": centers, "scales": scales,
            "coefficients": [line[-1] for line in matrix], "penalty": penalty}


def ridge_predict(model, values):
    return model["intercept"] + sum((x - m) / s * beta for x, m, s, beta in zip(
        values, model["centers"], model["scales"], model["coefficients"], strict=True))


def logistic_fit(rows, scaling, *, iterations=150):
    """Deterministic batch gradient descent on training-only standardized inputs."""
    def normalized(values):
        return [1.0, *(float((value - center) / scale) for value, center, scale in zip(
            values, scaling["centers"], scaling["scales"], strict=True))]
    inputs = [normalized(row.features) for row in rows]
    targets = [float(row.label) for row in rows]
    weights = [0.0] * len(inputs[0])
    for _ in range(iterations):
        errors = [_sigmoid(sum(a * b for a, b in zip(weights, item, strict=True))) - target
                  for item, target in zip(inputs, targets, strict=True)]
        weights = [value - .1 * (sum(error * item[j] for error, item in zip(errors, inputs, strict=True))
                                  / len(rows) + (.01 * value if j else 0))
                   for j, value in enumerate(weights)]
    return {"centers": scaling["centers"], "scales": scaling["scales"], "weights": weights}


def _sigmoid(value):
    return 1 / (1 + exp(-max(-40, min(40, value))))


def logistic_predict(model, values):
    linear = model["weights"][0] + sum(weight * float((x - m) / s) for x, m, s, weight in zip(
        values, model["centers"], model["scales"], model["weights"][1:], strict=True))
    return Decimal(str(_sigmoid(linear)))


def scores(actual, predicted):
    errors = [p - a for a, p in zip(actual, predicted, strict=True)]
    center = sum(actual) / len(actual)
    variation = sum((value - center) ** 2 for value in actual)
    return {"mae": mean_absolute_error(actual, predicted),
            "rmse": (sum(e * e for e in errors) / len(errors)).sqrt(),
            "r_squared": 1 - sum(e * e for e in errors) / variation if variation else None,
            "bias": sum(errors) / len(errors),
            "directional_hit_rate": Decimal(sum((a > 0) == (p > 0)
                                                 for a, p in zip(actual, predicted, strict=True))) / len(actual)}


def classification_scores(actual, predicted):
    tp, tn, fp, fn = (sum(a == target and p == guess for a, p in zip(actual, predicted, strict=True))
                      for target, guess in ((1, 1), (0, 0), (0, 1), (1, 0)))
    ratio = lambda numerator, denominator: Decimal(numerator) / denominator if denominator else None
    recall, specificity = ratio(tp, tp + fn), ratio(tn, tn + fp)
    return {"balanced_accuracy": (recall + specificity) / 2
            if recall is not None and specificity is not None else None,
            "precision": ratio(tp, tp + fp), "recall": recall, "f1": ratio(2 * tp, 2 * tp + fp + fn),
            "confusion": {"tp": tp, "tn": tn, "fp": fp, "fn": fn}}


def probability_scores(actual, probabilities):
    positives = [p for a, p in zip(actual, probabilities, strict=True) if a == 1]
    negatives = [p for a, p in zip(actual, probabilities, strict=True) if a == 0]
    return {"brier": sum((p-a)**2 for a, p in zip(actual, probabilities, strict=True)) / len(actual),
            "roc_auc": sum((Decimal(1) if p > n else Decimal(".5") if p == n else Decimal(0))
                           for p in positives for n in negatives) / (len(positives) * len(negatives))
            if positives and negatives else None}


def walk_forward(dataset, *, min_train=30, block=10, rolling=None, embargo_days=0):
    rows = list(dataset.rows)
    if (min_train < 2 or block < 1 or embargo_days < 0
            or any(a.as_of >= b.as_of for a, b in zip(rows, rows[1:]))
            or any(row.issuer != dataset.security for row in rows)):
        raise ValueError("invalid_walk_forward_configuration")
    from datetime import timedelta

    folds = []
    for start in range(min_train, len(rows) - block + 1, block):
        test = rows[start:start+block]
        boundary = test[0].cutoff - timedelta(days=embargo_days)
        train = [row for row in rows[:start] if row.label_available < boundary and row.label_end < test[0].as_of]
        if rolling is not None:
            if rolling < min_train:
                raise ValueError("rolling_window_below_minimum")
            train = train[-rolling:]
        if len(train) < min_train:
            continue
        mean = MeanBaseline()
        mean.fit(train)
        model = train_ridge(train)
        actual = [row.label for row in test]
        predicted = [ridge_predict(model, row.features) for row in test]
        if dataset.task in {"volatility", "drawdown"}:
            predicted = [max(Decimal(0), value) for value in predicted]
        candidates = {"zero": [Decimal(0)] * len(test), "mean": mean.predict([r.features for r in test]),
                      "persistence": [(-row.features[4] if dataset.task == "drawdown" else
                                       row.features[2 if dataset.task == "volatility" else 0])
                                      for row in test], "ridge": predicted}
        classification = dataset.task in {"direction", "regime"}
        if classification:
            logistic = logistic_fit(train, model)
            probabilities = [logistic_predict(logistic, row.features) for row in test]
            candidates = {"majority": [Decimal(mean.value >= Decimal(".5"))] * len(test),
                          "ridge_direction": [Decimal(value >= Decimal(".5")) for value in predicted],
                          "logistic": [Decimal(value >= Decimal(".5")) for value in probabilities]}
        card = {name: (classification_scores if classification else scores)(
            actual, values) for name, values in candidates.items()}
        if classification:
            card["logistic"].update(probability_scores(actual, probabilities))
            model = {"ridge": model, "logistic": logistic}
            predicted = probabilities
        folds.append({"train_count": len(train), "test_count": len(test), "test_start": test[0].as_of,
                      "test_end": test[-1].as_of, "latest_training_label": max(r.label_available for r in train),
                      "scores": card,
                      "predictions": list(zip([row.as_of for row in test], predicted, actual, strict=True)),
                      "latest_test_label": max(row.label_available for row in test),
                      "model": model})
    if not folds:
        raise ValueError("insufficient_purged_folds")
    return folds


def empirical_interval(folds, *, minimum=20):
    if len(folds) < 2:
        return {"status": "unavailable"}
    final = folds[-1]
    cutoff = datetime.combine(final["test_start"], time.max, timezone.utc)
    residuals = sorted(abs(pred - actual) for fold in folds[:-1] if fold["latest_test_label"] < cutoff
                       for _, pred, actual in fold["predictions"])
    if len(residuals) < minimum:
        return {"status": "unavailable", "calibration_cases": len(residuals)}
    # Nearest-rank empirical 90th percentile, measured on a later fold.
    radius = residuals[(9 * len(residuals) + 9) // 10 - 1]
    terminal = final["predictions"]
    return {"status": "empirical_research_only", "radius": radius, "calibration_cases": len(residuals),
            "holdout_cases": len(terminal),
            "observed_coverage": Decimal(sum(abs(pred - actual) <= radius
                                            for _, pred, actual in terminal)) / len(terminal)}
