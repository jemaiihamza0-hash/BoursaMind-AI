"""Single-security, next-session open-to-close mathematical simulation."""
from decimal import Decimal
from datetime import datetime, time, timezone
from .market_analytics import series


def simulate(rows, calendar, signals, *, cash=Decimal(10000), fee=Decimal(".001"),
             slippage=Decimal(".001"), position_fraction=Decimal(".20"),
             participation=Decimal(".01"), action_dates=()):
    if (cash <= 0 or not 0 <= fee < 1 or not 0 <= slippage < 1
            or not 0 < position_fraction <= 1 or not 0 < participation <= 1):
        raise ValueError("invalid_execution_assumptions")
    days = sorted(set(calendar))
    if len(days) != len(calendar):
        raise ValueError("duplicate_calendar_session")
    observations = {row.session: row for row in series(rows)}
    if set(observations) - set(days):
        raise ValueError("off_calendar_observation")
    actions = set(action_dates)
    initial, trades, skipped = cash, [], []
    for prior, day in zip(days, days[1:]):
        if signals.get(prior, Decimal(0)) <= 0:
            continue
        row = observations.get(day)
        if (row is None or row.status != "traded" or row.price_basis != "raw" or row.instrument_type != "equity"
                or row.open is None or row.close is None or not row.volume or day in actions or row.action_ids):
            skipped.append(day)
            continue
        # Size from the prior day's known volume rather than same-session realized volume.
        previous = observations.get(prior)
        cutoff = datetime.combine(prior, time.max, timezone.utc)
        if (previous is None or not previous.volume or previous.published_at is None
                or max(previous.published_at, previous.retrieved_at) > cutoff):
            skipped.append(day)
            continue
        entry = row.open * (1 + slippage) * (1 + fee)
        exit_price = row.close * (1 - slippage) * (1 - fee)
        shares = min(int(cash * position_fraction / entry), int(previous.volume * participation))
        # A realized session volume cap is a retrospective fill eligibility check, not a signal.
        if shares <= 0 or shares > int(row.volume * participation):
            skipped.append(day)
            continue
        pnl = shares * (exit_price - entry)
        cash += pnl
        trades.append({"signal": prior, "entry_and_exit_session": day, "shares": shares,
                       "entry_with_costs": entry, "exit_with_costs": exit_price, "pnl": pnl})
    return {"status": "mathematical_simulation", "starting_cash": initial, "ending_cash": cash,
            "return": cash / initial - 1, "trades": trades, "skipped": skipped}
