"""As-of valuation using admitted local releases and the financial contract."""
from datetime import date
from decimal import Decimal, localcontext, Context
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path

from .financial_contract_evidence import EvidenceRefusal, PeriodEvidence, admit_filing, admit_observation
from .financial_models import (
    AccountingScope, CalculationOperand, CalculationResult, FINANCIAL_INDICATORS,
    Source, calculate_indicator, indicator_value,
)
from .lake_models import CorporateAction, Security
from .market_reasoning import admitted_actions, admitted_releases, admitted_rows

MARKET_METRICS = {"price_to_earnings", "price_to_book", "dividend_yield_pct"}


def configured_valuation_periods():
    """Read optional operator-pinned fiscal metadata; no dates are inferred."""
    name = os.getenv("BOURSAMIND_VALUATION_PERIODS_FILE")
    expected = os.getenv("BOURSAMIND_VALUATION_PERIODS_SHA256")
    if not name or not expected or not Path(name).is_absolute():
        return {}
    try:
        with Path(name).open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144 or sha256(raw).hexdigest() != expected:
            return {}
        periods = {}
        for row in json.loads(raw):
            key = (row["document_sha256"], row["scope"], date.fromisoformat(row["end"]))
            if key in periods:
                return {}
            periods[key] = PeriodEvidence.model_validate(row["evidence"])
        return periods
    except (ValueError, TypeError, KeyError, OSError):
        return {}


def _ref(status, reason):
    raise EvidenceRefusal(status, reason)


def _market_ref(reason):
    _ref("insufficient_market_data", reason)


def _source(item, kind, reference, value):
    return Source(filename=item.source_id, page=None, bbox=(0, 0, 0, 0), method=kind,
                  raw_cell=str(value), document_hash=item.source_sha256,
                  market_reference={"reference": reference, "retrieved_at": item.retrieved_at.isoformat(),
                                    **({"published_at": item.published_at.isoformat()} if item.published_at else {})})


def _security(root, company, period):
    candidates = []
    for _, _, rows in admitted_releases(root, "securities"):
        for data in rows:
            row = Security.model_validate(data)
            if (row.issuer_id == company and row.effective_from <= period
                    and (row.effective_to is None or period <= row.effective_to)):
                candidates.append(row)
    if not candidates:
        _market_ref("unknown_security")
    signatures = {(r.security_id, r.symbol, r.isin, r.currency, r.ordinary_share_basis) for r in candidates}
    if len(signatures) != 1:
        _market_ref("ambiguous_security")
    row = min(candidates, key=lambda item: (item.source_id, item.source_sha256))
    if row.currency is None or row.ordinary_share_basis != "ordinary_only":
        _market_ref("incompatible_security")
    return row


def _filing_fact(snapshot, key, period, scope, valuation_date, unit, statement):
    rows = [row for row in snapshot.observations if row.metric == key and row.period == period
            and row.statement == statement and row.scope == scope]
    if not rows:
        if any(row.metric == key and row.period == period and row.statement == statement
               for row in snapshot.observations):
            _ref("incompatible_scope", "incompatible_scope")
        _ref("missing_input", "missing_operand")
    verified = [row for row in rows if row.status == "VERIFIED"]
    if not verified:
        _ref("unverified_input", "unverified_evidence")
    if len({(row.value, row.currency, row.unit, row.publication_date) for row in verified}) > 1:
        _ref("conflicting_sources", "conflicting_evidence")
    for row in verified:
        admit_observation(snapshot, row)
        if row.unit != unit:
            _ref("invalid_input", "incompatible_unit")
        if row.publication_date is None:
            _market_ref("unknown_publication_date")
        # A date-only filing cannot establish availability before the same day's close.
        if row.publication_date >= valuation_date:
            _market_ref("future_publication_date")
        if row.publication_date < row.period:
            _ref("incompatible_period", "incompatible_period")
    return min(verified, key=lambda row: (row.source.page, row.source.bbox))


def _capital_actions(root, security, start, valuation_date, close):
    try:
        actions, coverage = admitted_actions(root, security.security_id, start, valuation_date)
    except ValueError as error:
        if str(error).startswith("conflicting"):
            _ref("conflicting_sources", "conflicting_evidence")
        _market_ref("unresolved_corporate_action")
    if (len({item.action_id for item in actions}) != len(actions)
            or not set(close.action_ids) <= {item.action_id for item in actions}
            or any(not item.verified or item.security_id != security.security_id
                   or item.kind not in {"dividend", "symbol_change"} for item in actions)):
        _market_ref("unresolved_corporate_action")
    return coverage


def _coverage_source(coverage, security):
    return Source(filename="corporate-action-coverage", page=None, bbox=(0, 0, 0, 0),
                  method="market_action_coverage", raw_cell="complete",
                  document_hash=coverage["sha256"], market_reference={
                      "reference": security.security_id, "start": coverage["start"],
                      "end": coverage["end"], "date_basis": coverage.get("date_basis", "ex_date"),
                  })


def _paid_dividends(root, security, start, end):
    matches, observed = [], []
    for metadata, checksum, records in admitted_releases(root, "corporate", security.security_id):
        rows = [CorporateAction.model_validate(record) for record in records]
        dividends = [row for row in rows if row.kind == "dividend"]
        if any(row.paid_on is None for row in dividends):
            _market_ref("incomplete_dividends")
        relevant = [row for row in dividends if start < row.paid_on <= end]
        observed.extend(relevant)
        for coverage in metadata.get("action_coverage", []):
            if (coverage.get("security_id") == security.security_id and coverage.get("sha256") == checksum
                    and coverage.get("date_basis") == "payment" and coverage.get("complete") is True
                    and date.fromisoformat(coverage["start"]) <= start
                    and date.fromisoformat(coverage["end"]) >= end):
                matches.append(relevant)
    if len(matches) != 1 or not matches[0]:
        _market_ref("incomplete_dividends")
    rows = matches[0]
    details = lambda row: (row.amount, row.currency, row.paid_on, row.ex_date, row.methodology, row.verified)
    values = {row.action_id: details(row) for row in rows}
    if len(values) != len(rows) or any(values.get(row.action_id) != details(row) for row in observed):
        _ref("conflicting_sources", "conflicting_evidence")
    if any(not row.verified or row.amount is None or row.currency != security.currency
           or row.methodology != "cash_per_post_event_share" or row.ex_date is None
           or not start < row.ex_date <= row.paid_on or row.announced_on is None
           or row.announced_on > row.paid_on or row.published_at is None
           or row.published_at.date() >= end or row.retrieved_at.date() < row.paid_on for row in rows):
        _market_ref("incomplete_dividends")
    return sorted(rows, key=lambda row: (row.paid_on, row.action_id))


def market_valuation(store, document_dir, lake_root, *, company, scope: AccountingScope, valuation_date,
                     metric_id, filing_period=None, periods=None, corrections=(), method=None):
    """No price carry-forward. Reject unresolved share-basis adjustments."""
    if metric_id not in MARKET_METRICS:
        raise ValueError("Unknown valuation indicator")
    definition = FINANCIAL_INDICATORS[metric_id]
    selected_method = method or {"price_to_earnings": "reported_eps", "price_to_book": "capitalization",
                                 "dividend_yield_pct": "cash_paid"}[metric_id]
    supported = {"price_to_earnings": {"reported_eps", "capitalization"},
                 "price_to_book": {"capitalization", "book_per_share"}, "dividend_yield_pct": {"cash_paid"}}
    if selected_method not in supported[metric_id]:
        raise ValueError("Incompatible valuation method")
    sources, operands = [], []

    def operand(name, value, unit, source, *, end=valuation_date, publication=None, start=None):
        item = CalculationOperand(
            name=name, value=value, unit=unit, company=company, scope=scope, fiscal_year=end.year,
            period_end=end, period_start=start, currency=None if unit == "shares" else security.currency,
            scale=1, status="VERIFIED", source=source, publication_date=publication,
            data_version=source.document_hash, security_id=security.security_id, market_date=valuation_date,
            coverage_complete=name == "dividend_per_share",
        )
        operands.append(item)

    try:
        security = _security(lake_root, company, valuation_date)
        identity = _source(security, "market_security", security.security_id, security.symbol)
        identity.market_reference.update({"effective_from": security.effective_from.isoformat(),
                                          "symbol": security.symbol, "currency": security.currency})
        if security.isin is not None:
            identity.market_reference["isin"] = security.isin
        if security.effective_to is not None:
            identity.market_reference["effective_to"] = security.effective_to.isoformat()
        sources.append(identity)
        rows, calendar = admitted_rows(lake_root, security.security_id, valuation_date.year)
        close = next((row for row in rows if row.session == valuation_date), None)
        if close is None or close.close is None:
            _market_ref("missing_market_price")
        if (close.security_id != security.security_id or close.instrument_type != "equity"
                or close.price_basis != "raw" or close.status != "traded" or close.close <= 0
                or valuation_date not in calendar):
            _market_ref("invalid_market_price")
        if close.currency != security.currency:
            _ref("incompatible_currency", "incompatible_currency")
        if close.retrieved_at.date() < valuation_date or (
                close.published_at is not None and close.published_at.date() != valuation_date):
            _market_ref("missing_market_date")
        operand("market_price", close.close, "market_price",
                _source(close, "market_close", valuation_date.isoformat(), close.close),
                publication=close.published_at.date() if close.published_at else None)
        with localcontext(Context(prec=128)):
            if metric_id == "dividend_yield_pct":
                try:
                    start = valuation_date.replace(year=valuation_date.year - 1)
                except ValueError:
                    start = valuation_date.replace(year=valuation_date.year - 1, day=28)
                sources.append(_coverage_source(
                    _capital_actions(lake_root, security, start, valuation_date, close), security))
                dividends = _paid_dividends(lake_root, security, start, valuation_date)
                citations = [_source(row, "market_dividend", f"{row.action_id}:{row.paid_on}", row.amount)
                             for row in dividends]
                sources.extend(citations)
                operand("dividend_per_share", sum(row.amount for row in dividends), "money_per_share",
                        citations[0], publication=max(row.published_at.date() for row in dividends), start=start)
            else:
                if filing_period is None or filing_period >= valuation_date:
                    _ref("incompatible_period", "incompatible_period")
                snapshot = admit_filing(store, document_dir, company=company, period=filing_period,
                                        scope=scope, corrections=corrections)

                def fact(key, unit, statement):
                    row = _filing_fact(snapshot, key, filing_period, scope, valuation_date, unit, statement)
                    if row.unit != "shares" and row.currency != security.currency:
                        _ref("incompatible_currency", "incompatible_currency")
                    sources.append(row.source)
                    return row

                def share_count(key, statement):
                    row = fact(key, "shares", statement)
                    if row.value <= 0 or row.value != row.value.to_integral_value():
                        _market_ref("incompatible_share_count")
                    return row

                if metric_id == "price_to_book":
                    equity = fact("parent_equity" if scope == "consolidated" else "equity", "money", "balance_sheet")
                    shares = share_count("closing_shares", "balance_sheet")
                    if close.shares_outstanding is not None and close.shares_outstanding != shares.value:
                        _market_ref("incompatible_share_count")
                    sources.append(_coverage_source(
                        _capital_actions(lake_root, security, filing_period, valuation_date, close), security))
                    operand("shares_outstanding", shares.value, "shares", shares.source,
                            end=filing_period, publication=shares.publication_date)
                    operand("attributable_equity", equity.value, "money", equity.source,
                            end=filing_period, publication=equity.publication_date)
                    if selected_method == "book_per_share" and equity.value > 0:
                        alternative = indicator_value("price_to_earnings", {
                            "market_price": Fraction(close.close),
                            "reported_eps": Fraction(equity.value) / Fraction(shares.value),
                        })
                        canonical = indicator_value("price_to_book", {
                            "market_price": Fraction(close.close), "shares_outstanding": Fraction(shares.value),
                            "attributable_equity": Fraction(equity.value),
                        })
                        if alternative != canonical:
                            _market_ref("incompatible_share_count")
                else:
                    metadata = (periods or {}).get((snapshot.document_hash, scope, filing_period))
                    if (metadata is None or not metadata.reference.strip() or not metadata.basis.strip()
                            or (filing_period - metadata.start).days not in {364, 365}):
                        _ref("incompatible_period", "incompatible_period")
                    sources.append(_coverage_source(
                        _capital_actions(lake_root, security, metadata.start, valuation_date, close), security))
                    if selected_method == "reported_eps":
                        eps = fact("reported_eps", "money_per_share", "income_statement")
                        value, source, publication = eps.value, eps.source, eps.publication_date
                    else:
                        earnings = fact("parent_income" if scope == "consolidated" else "net_income",
                                        "money", "income_statement")
                        weighted = share_count("weighted_shares", "income_statement")
                        closing = share_count("closing_shares", "balance_sheet")
                        if weighted.value != closing.value:
                            _market_ref("incompatible_share_count")
                        if close.shares_outstanding is not None and close.shares_outstanding != closing.value:
                            _market_ref("incompatible_share_count")
                        with localcontext(Context(prec=38)):
                            value = earnings.value / weighted.value
                        source = earnings.source
                        publication = max(earnings.publication_date, weighted.publication_date, closing.publication_date)
                    operand("reported_eps", value, "money_per_share", source, end=filing_period,
                            publication=publication, start=metadata.start)
        result = calculate_indicator(metric_id, operands, period=valuation_date, scope=scope)
        return result.model_copy(update={"sources": tuple(sources) + result.sources})
    except EvidenceRefusal as error:
        status, reason = error.status, error.reason
    except (ValueError, KeyError, OSError, ImportError) as error:
        status, reason = ("conflicting_sources", "conflicting_evidence") if str(error).startswith("conflicting") else (
            "insufficient_market_data", "incomplete_market_coverage")
    return CalculationResult(metric_id=metric_id, formula_version=definition.formula_version,
                             status=status, unit=definition.result_unit, period=valuation_date,
                             scope=scope, operands=tuple(operands),
                             sources=tuple(sources) + tuple(row.source for row in operands),
                             unavailable_reason=reason)
