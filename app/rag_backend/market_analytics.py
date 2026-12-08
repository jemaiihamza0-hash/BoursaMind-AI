"""Deterministic, Decimal market statistics over admitted lake observations."""
from decimal import Decimal
from statistics import stdev


def series(rows):
    ordered = sorted(rows, key=lambda row: row.session)
    if len({(row.security_id, row.currency, row.price_unit) for row in ordered}) > 1:
        raise ValueError("incompatible_series")
    if len({row.session for row in ordered}) != len(ordered):
        raise ValueError("duplicate_session")
    return ordered


def analytics(rows, *, calendar=None, window=5, annual_sessions=None):
    if window < 2 or (annual_sessions is not None and annual_sessions <= 0):
        raise ValueError("invalid_window_or_annualization")
    ordered = series(rows)
    by_date = {row.session: row for row in ordered}
    days = sorted(set(calendar)) if calendar is not None else list(by_date)
    if set(by_date) - set(days):
        raise ValueError("off_calendar_session")
    prices = {day: row.close for day, row in by_date.items() if row.status == "traded" and row.close is not None}
    returns, rolling, rebased, drawdowns = {}, {}, {}, {}
    peak = base = None
    for index, day in enumerate(days):
        close = prices.get(day)
        if close is None:
            continue
        base = base or close
        peak = max(peak or close, close)
        rebased[day] = 100 * close / base
        drawdowns[day] = close / peak - 1
        if index and days[index - 1] in prices and calendar is not None:
            ratio = close / prices[days[index - 1]]
            returns[day] = {"simple": ratio - 1, "log": ratio.ln()}
        if index >= window and all(d in returns for d in days[index-window+1:index+1]):
            sample = [returns[d]["simple"] for d in days[index-window+1:index+1]]
            rolling[day] = {"return": close / prices[days[index-window]] - 1, "volatility": stdev(sample)}
    sample = [item["simple"] for item in returns.values()]
    volatility = stdev(sample) if len(sample) >= 2 else None
    def mean(field):
        values = {row.session: getattr(row, field) for row in ordered
                  if row.status == "traded" and getattr(row, field) is not None}
        amounts = list(values.values())
        adjacent_changes = {day: values[day] - values[prior]
                            for prior, day in zip(days, days[1:])
                            if calendar is not None and prior in values and day in values}
        return {"mean": sum(amounts, Decimal(0)) / len(amounts) if amounts else None,
                "count": len(amounts), "adjacent_changes": adjacent_changes}
    closes = list(prices.values())
    return {"price_basis": "raw", "price_change": closes[-1] - closes[0] if len(closes) >= 2 else None,
            "cumulative_return": closes[-1] / closes[0] - 1 if len(closes) >= 2 else None,
            "returns": returns, "rolling": rolling, "rebased": rebased, "drawdowns": drawdowns,
            "maximum_drawdown": min(drawdowns.values(), default=None), "sample_volatility": volatility,
            "annual_sessions": annual_sessions,
            "annualized_volatility": volatility * Decimal(annual_sessions).sqrt()
            if volatility is not None and annual_sessions is not None and len(sample) == len(days) - 1 else None,
            "volume": mean("volume"), "turnover": mean("turnover"),
            "session_status": {row.session: row.status for row in ordered},
            "review_flags": [{"session": day, "reason": "reported_previous_close_differs"}
                             for prior, day in zip(days, days[1:])
                             if calendar is not None and prior in prices and day in by_date
                             and by_date[day].previous_close is not None
                             and by_date[day].previous_close != prices[prior]],
            "missing_sessions": [day for day in days if day not in by_date] if calendar is not None else None,
            "coverage": Decimal(len(by_date)) / len(days) if days and calendar is not None else None}


def compare_prices(left, right):
    a, b = ({row.session: row.close for row in series(rows) if row.status == "traded" and row.close is not None}
            for rows in (left, right))
    dates = sorted(a.keys() & b.keys())
    returns = [values[dates[-1]] / values[dates[0]] - 1 for values in (a, b)] if len(dates) >= 2 else None
    return {"common_dates": dates, "raw_price_returns": returns,
            "relative_return_difference": returns[0] - returns[1] if returns else None}


def split_adjusted(rows, actions, *, complete=False):
    ordered = series(rows)
    if not complete:
        raise ValueError("corporate_action_coverage_unknown")
    result = {row.session: row.close for row in ordered if row.close is not None}
    seen = set()
    for action in actions:
        if (not ordered or action.security_id != ordered[0].security_id or action.action_id in seen
                or action.kind not in {"split", "reverse_split", "bonus"}
                or not action.verified or action.methodology != "new_shares_per_old_share"
                or not action.ratio or not action.ex_date
                or (action.ratio >= 1 if action.kind == "reverse_split" else action.ratio <= 1)):
            raise ValueError("unsupported_or_conflicting_corporate_action")
        seen.add(action.action_id)
        for day in result:
            if day < action.ex_date <= ordered[-1].session:
                result[day] /= action.ratio
    if any(not set(row.action_ids) <= seen for row in ordered):
        raise ValueError("missing_referenced_corporate_action")
    return {"price_basis": "split_adjusted", "closes": result}


def adjusted_series(rows, actions, calendar, basis):
    """Uses only actions admitted for the requested window by the caller."""
    ordered = series(rows)
    if (basis not in {"SPLIT_ADJUSTED_PRICE", "DIVIDEND_ADJUSTED_PRICE", "TOTAL_RETURN_INDEX"}
            or len(ordered) < 2 or any(row.price_basis != "raw" or row.instrument_type != "equity"
                                     or row.close is None for row in ordered)):
        raise ValueError("ineligible_raw_price_series")
    days = [row.session for row in ordered]
    if days != sorted(day for day in set(calendar) if days[0] <= day <= days[-1]):
        raise ValueError("incomplete_price_calendar")
    if len({item.action_id for item in actions}) != len(actions):
        raise ValueError("duplicate_corporate_action")
    events = {}
    for action in actions:
        if (not action.verified or action.security_id != ordered[0].security_id
                or action.ex_date not in days[1:]):
            raise ValueError("ineligible_corporate_action")
        events.setdefault(action.ex_date, []).append(action)
    if any(not set(row.action_ids) <= {item.action_id for item in actions} for row in ordered):
        raise ValueError("missing_referenced_corporate_action")
    divisions = {}
    cash = {}
    for day, items in events.items():
        division = Decimal(1)
        dividend = Decimal(0)
        for item in items:
            if item.kind in {"split", "reverse_split", "bonus"}:
                if (item.methodology != "new_shares_per_old_share" or not item.ratio
                        or (item.ratio >= 1 if item.kind == "reverse_split" else item.ratio <= 1)):
                    raise ValueError("invalid_split_factor")
                division *= item.ratio
            elif item.kind == "dividend":
                if item.methodology != "cash_per_post_event_share" or item.amount is None or item.currency != "TND":
                    raise ValueError("ineligible_cash_dividend")
                dividend += item.amount
            else:
                raise ValueError("unsupported_corporate_action")
        divisions[day], cash[day] = division, dividend
    result = []
    if basis == "TOTAL_RETURN_INDEX":
        level = Decimal(100)
        for index, row in enumerate(ordered):
            operation = None
            if index:
                prior = ordered[index - 1].close / divisions.get(row.session, 1)
                operation = (row.close + cash.get(row.session, 0)) / prior
                level *= operation
            result.append((row, level, operation, events.get(row.session, [])))
    else:
        factor = Decimal(1)
        applied = []
        for index in range(len(ordered) - 1, -1, -1):
            row = ordered[index]
            result.append((row, row.close * factor, factor, list(applied)))
            if row.session in events:
                division = divisions[row.session]
                factor /= division
                if basis == "DIVIDEND_ADJUSTED_PRICE":
                    prior = ordered[index - 1].close / division
                    dividend = cash[row.session]
                    if dividend >= prior:
                        raise ValueError("invalid_cash_adjustment")
                    factor *= (prior - dividend) / prior
                applied.extend(item for item in events[row.session]
                               if basis != "SPLIT_ADJUSTED_PRICE" or item.kind != "dividend")
        result.reverse()
    return [{"session": row.session, "raw_close": row.close, "value": value, "operation": operation,
             "methodology": basis + "/v1", "source": row, "actions": refs}
            for row, value, operation, refs in result]


def sector_performance(series_by_member, calendar):
    days = sorted(set(calendar))
    if len(days) < 2 or not series_by_member:
        raise ValueError("inadequate_sector_coverage")
    returns = []
    for key, rows in series_by_member.items():
        ordered = series(rows)
        if ([row.session for row in ordered] != days or any(
                row.close is None or row.instrument_type != "equity" or row.price_basis != "raw"
                or row.security_id != key for row in ordered)):
            raise ValueError("inadequate_sector_coverage")
        returns.append(ordered[-1].close / ordered[0].close - 1)
    return {"sector_equal_weight_return": sum(returns, Decimal(0)) / len(returns),
            "members": list(series_by_member), "start": days[0], "end": days[-1],
            "methodology": "equal_weight_at_start_raw_price_buy_and_hold"}
