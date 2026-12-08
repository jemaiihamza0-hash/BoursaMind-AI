"""Presentation-specific accounting checks. Inputs use signed, normalized values."""
from collections import defaultdict
from decimal import Decimal

from .financial_models import Check
from .financial_query import normalized_text

VERSION = "sector-v1"

# Match exact labels within their statement. A missing or differently presented
# component is inconclusive, never an implied zero.
RULES = {
    "bank": (
        ("net_banking_income", "income_statement", "produit net bancaire",
         ("total des produits d exploitation bancaire", "total des charges d exploitation bancaire")),
        ("bank_balance_including_minority", "balance_sheet", "total des actifs",
         ("total des passifs", "total des capitaux propres", "total des interets minoritaires")),
    ),
    "insurance": (
        ("earned_premiums", "income_statement", "primes acquises",
         ("primes emises", "variation des primes non acquises")),
    ),
    "leasing": (
        ("net_financial_service_income", "income_statement", "produit net",
         ("total des produits d exploitation", "cout des operations de location longue duree",
          "interets et charges assimilees")),
    ),
    "investment": (
        ("investment_operating_income", "income_statement", "total des produits d exploitation",
         ("dividendes des participations non cotees", "dividendes des placements cotes",
          "plus value de cessions des placements", "revenus des placements monetaires",
          "autres produits d exploitation", "reprises sur provisions anterieures")),
        ("investment_liabilities_and_equity", "balance_sheet", "total des capitaux propres et des passifs",
         ("total des passifs", "total des capitaux propres avant affectation")),
    ),
}


def presentation_sector(observations):
    if any(row.insurance_section for row in observations):
        return "insurance"
    labels = {normalized_text(row.label) for row in observations if row.statement == "income_statement"}
    matches = [sector for sector, rules in RULES.items() if any(
        total in labels and any(component in labels for component in parts)
        for _, statement, total, parts in rules if statement == "income_statement"
        and (sector != "investment" or parts[0] in labels))]
    return matches[0] if len(matches) == 1 else "industrial"


def checks_for(observations, sector):
    if sector not in RULES and sector != "industrial":
        raise ValueError("An explicit supported reporting sector is required")
    groups = defaultdict(list)
    for row in observations:
        groups[row.company, row.source.document_hash, row.scope, row.period].append(row)
    for (_, _, scope, period), rows in groups.items():
        if sector != "industrial":
            yield Check(rule=f"{VERSION}:industrial_revenue_convention", outcome="not_applicable",
                        scope=scope, period=period, detail=f"{sector} uses a dedicated presentation")
        if sector == "insurance" and not any(row.insurance_basis for row in rows):
            yield Check(rule=f"{VERSION}:insurance_technical_result", outcome="inconclusive",
                        scope=scope, period=period,
                        detail="Requires identified gross, ceded and net columns and life/non-life section")
        if sector == "insurance":
            yield from insurance_checks(rows, scope, period)
        for name, statement, total, components in RULES.get(sector, ()):
            by_label = defaultdict(list)
            for row in rows:
                if row.statement == statement:
                    by_label[normalized_text(row.label)].append(row)
            selected = [by_label[label] for label in (total, *components)]
            outcome = "inconclusive"
            evidence = []
            if (scope != "unknown" and all(len(cells) == 1 for cells in selected)
                    and all(cells[0].currency == "TND" and cells[0].unit == "money"
                            and cells[0].scale and cells[0].scale > 0 for cells in selected)):
                facts = [cells[0] for cells in selected]
                difference = facts[0].value - sum((row.value for row in facts[1:]), Decimal(0))
                tolerance = Decimal(max(row.scale for row in facts)) * Decimal(len(facts)) / 2
                outcome = "pass" if abs(difference) <= tolerance else "fail"
                detail = f"Signed components differ from the reported subtotal by {difference} TND (tolerance {tolerance})"
                evidence = [row.source for row in facts]
            else:
                detail = "Requires one exact, compatible cell per line in the same filing, scope and period"
            yield Check(rule=f"{VERSION}:{name}", outcome=outcome, scope=scope, period=period,
                        detail=detail, evidence=evidence)


def insurance_checks(rows, scope, period):
    by_identity = defaultdict(list)
    for row in rows:
        if row.insurance_section and row.insurance_basis:
            by_identity[row.insurance_section, row.insurance_basis, row.metric].append(row)
    sections = {key[0] for key in by_identity}
    for section in sorted(sections):
        for metric in (("technical_provisions", "insurance_liabilities") if section == "balance"
                       else ("written_premiums", "earned_premiums", "technical_result")):
            if section == "balance":
                components = ("unearned_premium_provision", "life_provision", "life_claims_provision",
                              "nonlife_claims_provision", "other_technical_provisions") if metric == "technical_provisions" else (
                                  "technical_provisions", "other_insurance_liabilities")
                formulas = [(basis, [(basis, metric), *((basis, part) for part in components)], [1] * len(components))
                            for basis in ("gross", "net")]
            else:
                formulas = [("net_of_cession", [("net", metric), ("gross", metric), ("ceded", metric)], [1, -1])]
            for name, identities, coefficients in formulas:
                cells = [by_identity[section, basis, key] for basis, key in identities]
                facts = []
                outcome = "inconclusive"
                detail = "Required period-, section- and basis-specific cells are missing, ambiguous or incompatible"
                if scope != "unknown" and all(len(cell) == 1 and cell[0].currency == "TND"
                                              and cell[0].unit == "money" and cell[0].scale
                                              and cell[0].scale > 0 for cell in cells):
                    facts = [cell[0] for cell in cells]
                    calculated = sum((fact.value * coefficient for fact, coefficient
                                      in zip(facts[1:], coefficients, strict=True)), Decimal(0))
                    delta = facts[0].value - calculated
                    tolerance = sum((Decimal(row.scale) for row in facts), Decimal(0)) / 2
                    outcome = "pass" if abs(delta) <= tolerance else "fail"
                    detail = f"Reported minus reconstructed subtotal is {delta} TND (rounding bound {tolerance})"
                yield Check(rule=f"{VERSION}:{section}:{metric}:{name}", outcome=outcome, scope=scope,
                            period=period, detail=detail, evidence=[fact.source for fact in facts])
