"""Deterministic reconciliation. Unknown inputs yield inconclusive checks."""
from collections import defaultdict
from decimal import Decimal

from .financial_models import Check, Observation

RULESET = "02.4.1"
IDENTITIES = (
    ("reported_operating_revenue_components", "line:total des produits d exploitation",
     ("revenue", "line:autres produits d exploitation", "line:production immobilisee")),
    ("current_liability_components", "current_liabilities",
     ("line:fournisseurs et comptes rattaches", "line:autres passifs courants", "current_financial_liabilities")),
    ("standalone_equity_components", "equity",
     ("line:total des capitaux propres avant resultat", "line:resultat de l exercice")),
    ("consolidated_parent_equity_components", "parent_equity",
     ("line:total des capitaux propres avant resultat de l exercice", "line:resultat consolide part du groupe")),
    ("standalone_pre_tax_profit", "line:resultat des activites ordinaires avant impot",
     ("operating_income", "line:charges financieres nettes", "line:produits des placements",
      "line:autres gains ordinaires", "line:autres pertes ordinaires")),
    ("consolidated_pre_tax_profit", "line:resultat des activites ordinaires",
     ("operating_income", "line:charges financieres nettes", "line:produits des placements",
      "line:autres gains ordinaires", "line:autres pertes ordinaires")),
    ("standalone_after_tax_profit", "line:resultat des activites ordinaires apres impot",
     ("line:resultat des activites ordinaires avant impot", "line:impot sur les benefices")),
    ("consolidated_after_tax_profit", "line:resultat des activites ordinaires apres impot",
     ("line:resultat des activites ordinaires", "line:impot sur les benefices")),
    ("asset_subtotals", "assets", ("current_assets", "noncurrent_assets")),
    ("liability_subtotals", "liabilities", ("current_liabilities", "noncurrent_liabilities")),
    ("balance_sheet", "assets", ("equity", "liabilities")),
    ("consolidated_balance_sheet", "assets", ("parent_equity", "noncontrolling_equity", "liabilities")),
    ("reported_balance_total", "assets", ("equity_and_liabilities",)),
    ("operating_revenue_total", "line:i total des revenus", ("revenue", "line:autres produits d exploitation")),
    ("consolidated_operating_revenue_total", "line:produits d exploitation",
     ("revenue", "line:production immobilisee", "line:autres produits d exploitation")),
    ("standalone_operating_income", "operating_income",
     ("line:i total des revenus", "line:ii total des charges d exploitation")),
    ("consolidated_operating_income", "operating_income",
     ("line:produits d exploitation", "line:variation de stock des pf et des encours",
      "line:achats d approvisionnements consommes", "line:charges de personnel",
      "line:dotations aux amortissements et aux provisions", "line:autres charges d exploitation")),
    ("net_income_cash_flow_input", "net_income", ("cash_flow_net_income_input",)),
    ("group_income_allocation", "net_income", ("parent_income", "minority_income")),
    ("net_cash_movement", "change_in_cash", ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")),
    ("cash_rollforward", "closing_cash", ("opening_cash", "change_in_cash")),
)

# Alternate standalone presentation with positive reported expense totals.
POSITIVE_EXPENSE_OPERATING_IDENTITY = (
    "standalone_operating_income_positive_expenses", "operating_income",
    ("line:total des produits d exploitation", "line:total des charges d exploitation"),
)


def review_identity(rule: str):
    """Expose one canonical accounting identity to the human-review verifier."""
    matches = [(total, parts) for name, total, parts in IDENTITIES if name == rule]
    if len(matches) != 1:
        raise ValueError(f"Unknown or duplicate accounting identity: {rule}")
    return matches[0]
NONNEGATIVE = {
    "assets", "current_assets", "noncurrent_assets", "liabilities", "current_liabilities",
    "noncurrent_liabilities", "gross_inventory", "long_term_borrowings", "current_financial_liabilities",
}
REQUIRED = {"assets", "liabilities", "revenue", "net_income", "operating_cash_flow",
            "investing_cash_flow", "financing_cash_flow", "change_in_cash", "opening_cash", "closing_cash"}
TOLERANCE = Decimal("2")
PRIMARY_LINES = {metric for _, total, parts in IDENTITIES for metric in (total, *parts)}


def validate(observations: list[Observation], *, sector: str | None = None) -> tuple[list[Observation], list[Check]]:
    from .sector_validation import checks_for, presentation_sector

    if sector is None:
        sector = presentation_sector(observations)
    groups = defaultdict(list)
    for index, obs in enumerate(observations):
        groups[obs.company, obs.source.document_hash, obs.scope, obs.period].append(index)
    checks = []
    verified = set()
    rejected = set()
    for (company, digest, scope, period), indices in groups.items():
        def record(rule, outcome, detail):
            checks.append(Check(rule=rule, outcome=outcome, detail=detail, scope=scope, period=period))

        candidates = defaultdict(list)
        for index in indices:
            obs = observations[index]
            if obs.statement != "notes" and not obs.insurance_basis:
                candidates[obs.metric].append(index)
        resolved = {}
        for metric, members in candidates.items():
            values = {(observations[i].value, observations[i].currency, observations[i].unit) for i in members}
            if len(values) > 1:
                if metric in PRIMARY_LINES or not metric.startswith("line:"):
                    rejected.update(members)
                    record("conflicting_cells", "fail", metric)
            elif scope != "unknown" and all(observations[i].scale and observations[i].currency == "TND"
                                            and observations[i].unit == "money" for i in members):
                resolved[metric] = members
                if metric in NONNEGATIVE and observations[members[0]].value < 0:
                    rejected.update(members)
                    record("unexpected_negative", "fail", metric)
                    del resolved[metric]
        mandatory = REQUIRED if sector == "industrial" else REQUIRED - {"revenue"}
        expected = mandatory | ({"parent_equity", "noncontrolling_equity"} if scope == "consolidated" else {"equity"})
        missing = sorted(expected - resolved.keys())
        record("required_fields", "inconclusive" if missing else "pass",
               ", ".join(missing) if missing else "Mandatory statement fields available")
        units_known = all(observations[i].scale and (observations[i].unit == "shares"
                                                       or observations[i].currency == "TND") for i in indices)
        record("currency_and_scale", "pass" if units_known else "inconclusive",
               "Amounts normalized to their base units" if units_known else "Unknown table currency or scale")
        prior_dates = {other_period for (issuer, version, other_scope, other_period) in groups
                       if (issuer, version, other_scope) == (company, digest, scope)
                       and other_period.year == period.year - 1}
        aligned = any((prior.month, prior.day) == (period.month, period.day) for prior in prior_dates)
        record("comparative_period", "pass" if aligned else "inconclusive",
               "Prior-year closing date aligns" if aligned else "No aligned prior-year closing date available")
        for rule, total, parts in IDENTITIES:
            if sector != "industrial" and ("revenue" in (total, *parts) or "operating_income" in (total, *parts)):
                continue
            if scope == "consolidated" and rule.startswith("standalone") or scope == "standalone" and rule.startswith("consolidated"):
                continue
            if scope == "consolidated" and rule in {"balance_sheet", "operating_revenue_total"}:
                continue
            if scope == "standalone" and rule == "group_income_allocation":
                continue
            if rule == "reported_operating_revenue_components" and total not in candidates:
                continue
            keys = (total, *parts)
            absent = [key for key in keys if key not in resolved]
            if absent:
                record(rule, "inconclusive", "Missing or ambiguous: " + ", ".join(absent))
                continue
            values = [observations[resolved[key][0]].value for key in keys]
            tolerance = TOLERANCE * max(observations[i].scale for key in keys for i in resolved[key])
            delta = values[0] - sum(values[1:])
            ok = abs(delta) <= tolerance
            record(rule, "pass" if ok else "fail", f"Difference {delta} TND; tolerance {tolerance} TND")
            if ok:
                verified.update(i for key in keys for i in resolved[key])
            else:
                # Arithmetic alone cannot identify which participating cell is wrong.
                rejected.update(i for key in keys for i in resolved[key])
    if sector != "industrial":
        checks.extend(checks_for(observations, sector))
    return [
        obs.model_copy(update={"status": "REJECTED" if i in rejected else
                               "VERIFIED" if i in verified else "REVIEW_REQUIRED"})
        for i, obs in enumerate(observations)
    ], checks
