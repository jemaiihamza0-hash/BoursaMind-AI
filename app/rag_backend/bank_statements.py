"""Tunisian bank financial statements (BCT / NCT 21 presentation) from extracted page text.

Only figures printed in the statements are returned; nothing is estimated. Each value keeps its
page, raw line, unit and period. Statement lines are read from the right: the last columns are
amounts ("(1 234)" is negative, "-" is nil), possibly preceded by a note reference and followed
by a variation column. When a line can be read in several ways (a bare note glued to an amount,
charges printed without sign) every reading is kept and the accounting identities choose:

- balance sheet: asset lines = total assets, liability lines = total liabilities, equity lines =
  total equity, total assets = total liabilities + equity (+ minority interests);
- income statement: PNB = banking income + banking expenses; PNB + operating lines = operating
  income; operating income + remaining lines = net income.

A value is VERIFIED when it takes part in an identity that holds exactly, with a single reading,
in its column. Other located values are EXTRACTED.
"""

import itertools
import math
import re
import unicodedata
from datetime import date
from decimal import Decimal

DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")


def normalize(text):
    return (text.translate(DASHES).replace("Ɵ", "ti").replace("\xa0", " ").replace(" ", " ")
            .replace("’", "'"))


def fold(text):
    text = unicodedata.normalize("NFKD", normalize(text).lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


# metric -> (statement, label pattern on the folded label, NCT code)
LINES = {
    "total_assets": ("balance_sheet", r"^total (des |de l')?actifs?$|^total de l'actif$", None),
    "total_liabilities": ("balance_sheet", r"^total (des |du )?passifs?$", None),
    "equity": ("balance_sheet", r"^total (des )?capitaux propres$", None),
    "minority_interests": ("balance_sheet",
                           r"interets minoritaires|part des minoritaires|ne donnant pas le controle", None),
    "loans": ("balance_sheet", r"^creances sur la clientele", "AC3"),
    "deposits": ("balance_sheet", r"^depots et avoirs de la clientele", "PA3"),
    "banking_income": ("income_statement", r"^total (des )?produits d'exploitation( bancaires?)?$", None),
    "banking_expenses": ("income_statement", r"^total (des )?charges d'exploitation( bancaires?)?$", None),
    "pnb": ("income_statement", r"^produit net bancaire$", None),
    "cost_of_risk": ("income_statement", r"corrections? de valeurs? sur creances", "PR5/CH4"),
    "staff_costs": ("income_statement", r"^frais de personnel|^charges de personnel", "CH6"),
    "general_expenses": ("income_statement", r"^charges generales d'exploitation", "CH7"),
    "depreciation": ("income_statement", r"^dotations aux amortissements", "CH8"),
    "operating_income": ("income_statement", r"^resultat d'exploitation$", None),
    "net_income": ("income_statement",
                   r"^resultat (net )?de l'exercice$|^resultat net (de la|du) periode$|^resultat net$"
                   r"|^resultat net consolide$", None),
    # Consolidated statements: net income attributable to the group, after minority interests.
    "net_income_group": ("income_statement",
                         r"^resultat net consolide de l'exercice$|part du groupe$|revenant au groupe", None),
}
EXPENSES = {"banking_expenses", "staff_costs", "general_expenses", "depreciation"}
UNITS = [(r"milliers? de dinars|mille dinars|1[ .]?000 (dt|dinars|tnd)|\bk ?\.? ?tnd\b|\bkdt\b|\bmdt\b"
          r"|milliers de dt|en millier", 1000),
         (r"millions? de dinars|\bmtnd\b|\ben md\b", 1_000_000),
         (r"\ben dinars\b|\(en dt\)|\ben dt\b|unite ?: ?dinar", 1)]
CODE = re.compile(r"\b(AC|PA|CP|PR|CH|HB)\s?(\d{1,2})(?:\s?[/-]\s?CH\s?(\d{1,2}))?\b")
NOTE = re.compile(r"\(\s*(?:note\s*\d+(?:[-.]\d+)*|\d+(?:[-.]\d+)+)\s*\)|\bnotes?\s+\d+(?:[-.]\d+)*", re.I)
BARE_NOTE = re.compile(r"(?<!\S)(?:[IVX]{1,4}(?:-\d+(?:[-.]\d+)*)?|\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)(?=\s)")
NOISE = re.compile(r"\(?[-+]?\d+(?:[.,]\d+)?\s?%\)?|\(\*+\)|\*|\bn\.?s\.?(?=\s|$)")
TAIL = re.compile(r"(?:(?<=\s)|^)((?:\(\s*\d[\d\s]*\)|-|\d+)(?:\s+(?:\(\s*\d[\d\s]*\)|-|\d+))*)\s*$")
MONTHS = {"janv": 1, "fevr": 2, "fev": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "aout": 8,
          "sept": 9, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
FULL_DATE = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})"
                       r"|(\d{1,2}) (janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre"
                       r"|novembre|decembre) (\d{4})")
SHORT_DATE = re.compile(r"\b(janv|fevr?|mars|avr|mai|juin|juil|aout|sept?|oct|nov|dec)\.?[- ]?(\d{4}|\d{2})\b")
YEAR = re.compile(r"(?<![\d/.,-])(20\d{2})(?![\d/.,])")


def month_end(year, month):
    following = date(year + month // 12, month % 12 + 1, 1)
    return date.fromordinal(following.toordinal() - 1)


def _month(word):
    return MONTHS.get(word[:4]) or MONTHS.get(word[:3])


def _full_dates(text):
    for match in FULL_DATE.finditer(text):
        try:
            if match.group(1):
                value = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
            else:
                value = date(int(match.group(6)), _month(match.group(5)), int(match.group(4)))
        except (ValueError, TypeError):
            continue
        if value.month in (3, 6, 9, 12) and value == month_end(value.year, value.month):
            yield value  # statement columns close on a quarter end


def columns(text):
    """Period of each amount column: from the column header line when there is one, otherwise
    from the month-end dates of the page header. Bare years take the closing day of the title."""
    head = fold(text[:2500])
    closing = next(_full_dates(head), None)
    variation = bool(re.search(r"variation|\bvar\b|\becart\b", head))
    for line in normalize(text[:2500]).splitlines()[:60]:
        folded = fold(line)
        found = list(_full_dates(folded))
        if len(found) < 2:
            found = [month_end(int(year) + (2000 if len(year) == 2 else 0), _month(word))
                     for word, year in SHORT_DATE.findall(folded)]
        if len(found) < 2:
            years = YEAR.findall(folded)
            words = re.sub(r"20\d{2}|notes?|variation|montant|exercice|publie|retraite|\ben\b|\bau\b|\bdu\b"
                           r"|\bdt\b|k?tnd|[^a-z]", "", folded)
            if len(years) >= 2 and len(words) < 12:
                month, day = (closing.month, closing.day) if closing else (12, 31)
                found = [date(int(year), month, day) for year in years]
        if len(found) >= 2 and len(re.sub(r"[^a-z]", "", folded)) < 80:
            return found[:4], variation
    # No single header line: month-end dates of the short header lines, prose excluded.
    header = fold(" ".join(line for line in normalize(text[:2500]).splitlines()
                           if len(re.sub(r"[^a-z]", "", fold(line))) < 80))
    return list(dict.fromkeys(_full_dates(header)))[:4], variation


def page_context(text):
    head = fold(text[:2500])
    scale = next((value for pattern, value in UNITS if re.search(pattern, head)), None)
    periods, variation = columns(text)
    return {"scale": scale, "periods": periods, "variation": variation,
            "scope": "consolidated" if "consolid" in head else "standalone"}


def _number(tokens):
    if len(tokens) == 1:
        return int(tokens[0])
    if 1 <= len(tokens[0]) <= 3 and all(len(token) == 3 for token in tokens[1:]):
        return int("".join(tokens))
    return None


def _readings(slots, index=0):
    """Every way of grouping the amount tokens into numbers."""
    if index == len(slots):
        yield ()
        return
    kind, payload = slots[index]
    if kind == "-":
        for rest in _readings(slots, index + 1):
            yield (None,) + rest
    elif kind == "(":
        value = _number(payload)
        if value is not None:
            for rest in _readings(slots, index + 1):
                yield (-value,) + rest
    else:
        end = index + 1
        while True:
            value = _number([slot[1] for slot in slots[index:end]])
            if value is not None:
                for rest in _readings(slots, end):
                    yield (value,) + rest
            if end == len(slots) or slots[end][0] != "d" or len(payload) > 3:
                return
            end += 1


def _spread(values):
    present = [abs(v) for v in values if v]
    return sum(abs(math.log10(a) - math.log10(b)) for a, b in zip(present, present[1:]))


def amounts(line, width, variation):
    """Possible amount tuples (one value per column) at the end of a line, best first, and the label."""
    body = NOISE.sub(" ", BARE_NOTE.sub(" ", NOTE.sub(" ", CODE.sub(" ", normalize(line))))).rstrip()
    match = TAIL.search(body)
    if not match:
        return [], body
    slots = []
    for atom in re.findall(r"\(\s*\d[\d\s]*\)|-|\d+", match.group(1))[-16:]:
        slots.append(("-", None) if atom == "-" else
                     ("(", atom.strip("() ").split()) if atom[0] == "(" else ("d", atom))
    scored = {}
    for reading in _readings(slots):
        for note in (0, 1):
            if note and not (type(reading[0]) is int and 0 < abs(reading[0]) < 1000):  # "12" or "(3)"
                continue
            rest = reading[note:]
            for extra in ((0, 1) if variation and width == 2 else (0,)):
                if len(rest) != width + extra:
                    continue
                values = rest[:width]
                score = _spread(values) + 0.6 * note
                if extra:
                    current, prior, change = (v or 0 for v in rest)
                    if current - prior != change:
                        continue
                    score -= 2
                if values not in scored or score < scored[values]:
                    scored[values] = score
    return sorted(scored, key=scored.get)[:4], body[:match.start()]


def canonical_code(match):
    if not match:
        return None
    code = f"{match.group(1)}{int(match.group(2))}"
    return f"{code}/CH{int(match.group(3))}" if match.group(3) else code


def parse_page(text, page):
    """Statement rows: label, NCT code and the possible amount readings."""
    context = page_context(text)
    width = len(context["periods"])
    if context["scale"] is None or width < 2:
        return context, []
    rows, pending, pending_code = [], "", None
    for raw in normalize(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        code = canonical_code(CODE.search(line))
        options, label = amounts(line, width, context["variation"])
        label = re.sub(r"^[\s\-:.]+", "", label).strip()
        if not options:
            pending, pending_code = (pending + " " + label).strip()[-200:], pending_code or code
            continue
        if not re.search(r"[a-z]{4}", fold(label)):
            label = pending
        elif pending_code and not code:
            label = pending + " " + label
        rows.append({"label": fold(label), "code": code or pending_code, "options": options,
                     "raw": line, "page": page})
        pending, pending_code = "", None
    return context, rows


def match_metrics(rows):
    found = {}
    for metric, (_, pattern, code) in LINES.items():
        for row in rows:
            if (code and row["code"] == code) or re.search(pattern, row["label"]):
                found[metric] = row
                break
    return found


def statement_type(found):
    balance = "total_assets" in found or "total_liabilities" in found
    income = "pnb" in found
    return "balance_sheet" if balance and not income else "income_statement" if income and not balance else None


def signed_options(row, charges_positive):
    """Readings of a row under the sign conventions the statement may use: when charges are
    printed without sign, a pure charge line is negative and a mixed line (PR5/CH4...) may be either."""
    if not charges_positive:
        return row["options"]
    label, code = row["label"], row["code"] or ""
    flipped = [tuple(-v if v else v for v in option) for option in row["options"]]
    if re.match(r"total (des )?charges", label) or re.fullmatch(r"CH\d+", code):
        return [option for option in flipped if all((v or 0) <= 0 for v in option)] or flipped
    if label.startswith(("total", "resultat", "produit net")) or re.fullmatch(r"PR\d+", code):
        return row["options"]
    return list(dict.fromkeys(row["options"] + flipped))


def solve(rows, width, options, limit=60000):
    """rows[0] is a total, rows[1:] its parts. Choose one reading per row so that the parts sum to
    the total. Returns ({row id: reading}, holding columns) when a single assignment holds in the
    current column (and in the most columns), otherwise (None, ()). Several assignments that
    hold equally well are decided by the readings' rank (no dropped note, closest columns)."""
    choices = [options(row) for row in rows]
    if math.prod(len(choice) for choice in choices) > limit:
        choices = [choice[:1] for choice in choices]
    best, solutions = -1, {}
    for combo in itertools.product(*choices):
        rank = sum(choice.index(option) for choice, option in zip(choices, combo))
        held = tuple(column for column in range(width) if combo[0][column] is not None
                     and sum(v[column] or 0 for v in combo[1:]) == combo[0][column])
        if 0 not in held or len(held) < best:
            continue
        if len(held) > best:
            best, solutions = len(held), {}
        solutions[combo] = (held, rank)
    if not solutions:
        return None, ()
    lowest = min(rank for _, rank in solutions.values())
    winners = [combo for combo, (_, rank) in solutions.items() if rank == lowest]
    if len(winners) != 1:
        return None, ()
    combo, held = winners[0], solutions[winners[0]][0]
    return {id(row): option for row, option in zip(rows, combo)}, held


def verify(statement, rows, found, width, charges_positive):
    chosen, verified, checks = {}, set(), []

    def options(row):
        return [chosen[id(row)]] if id(row) in chosen else signed_options(row, charges_positive)

    def run(name, total, parts, members):
        parts = [part for part in parts if part is not total]
        if not total or not parts:
            return
        choice, held = solve([total] + parts, width, options)
        checks.append({"identity": name, "holds": bool(held), "columns": list(held)})
        if choice:
            chosen.update(choice)
            involved = {id(total)} | {id(part) for part in parts}
            verified.update((metric, column) for metric, row in found.items()
                            if id(row) in involved and metric in members for column in held)

    def section(start, end, prefix):
        span = [r for r in rows[(rows.index(start) + 1 if start else 0):rows.index(end)]
                if not r["label"].startswith("total")]
        if sum(1 for r in rows if r["code"]) >= 3:
            return [r for r in span if r["code"] and r["code"].startswith(prefix)]
        return [r for r in span if not re.match(r"^[a-h][-)]\s|^- ", r["raw"])]

    def between(start, end):
        return [r for r in rows[rows.index(start) + 1:rows.index(end)]
                if not r["label"].startswith(("total", "resultat"))]

    get = found.get
    if statement == "balance_sheet":
        assets, liabilities, equity = get("total_assets"), get("total_liabilities"), get("equity")
        if assets and liabilities and equity:
            extra = [get("minority_interests")] if get("minority_interests") else []
            run("total assets = total liabilities + equity", assets, [liabilities, equity] + extra,
                {"total_assets", "total_liabilities", "equity", "minority_interests"})
        if assets:
            run("asset lines = total assets", assets, section(None, assets, "AC"), {"total_assets", "loans"})
        if assets and liabilities and rows.index(liabilities) > rows.index(assets):
            run("liability lines = total liabilities", liabilities, section(assets, liabilities, "PA"),
                {"total_liabilities", "deposits"})
        if liabilities and equity and rows.index(equity) > rows.index(liabilities):
            run("equity lines = total equity", equity, section(liabilities, equity, "CP"), {"equity"})
    else:
        income, expenses, pnb = get("banking_income"), get("banking_expenses"), get("pnb")
        if income and expenses and pnb:
            run("PNB = banking income + banking expenses", pnb, [income, expenses],
                {"pnb", "banking_income", "banking_expenses"})
        operating, net = get("operating_income"), get("net_income")
        if pnb and operating and rows.index(operating) > rows.index(pnb):
            run("PNB + operating lines = operating income", operating, [pnb] + between(pnb, operating),
                {"operating_income", "cost_of_risk", "staff_costs", "general_expenses", "depreciation", "pnb"})
            if net and rows.index(net) > rows.index(operating):
                run("operating income + other lines = net income", net, [operating] + between(operating, net),
                    {"net_income", "operating_income"})
        group = get("net_income_group")
        if net and group and group is not net and rows.index(group) > rows.index(net):
            minority = [r for r in rows[rows.index(net) + 1:rows.index(group)] if "minoritaires" in r["label"]]
            if len(minority) == 1:
                # The minority share is printed with either sign; the identity decides.
                share = minority[0]
                saved = share["options"]
                share["options"] = list(dict.fromkeys(saved + [tuple(-v if v else v for v in o) for o in saved]))
                run("net income - minority interests = group net income", group, [net, share],
                    {"net_income_group", "net_income"})
                share["options"] = saved
    return chosen, verified, checks


def statement_observations(pages):
    """pages: list of (page_number, text). Returns observations and identity checks."""
    observations, checks = [], []
    for page, text in pages:
        context, rows = parse_page(text, page)
        found = match_metrics(rows)
        statement = statement_type(found)
        if not statement:
            continue
        found = {m: r for m, r in found.items() if LINES[m][0] == statement}
        width = len(context["periods"])
        first = lambda row: row["options"][0][0] or 0
        charges_positive = (first(found["banking_expenses"]) > 0 if "banking_expenses" in found
                            else any(re.fullmatch(r"CH\d+", r["code"] or "") and first(r) > 0 for r in rows))
        chosen, verified, page_checks = verify(statement, rows, found, width, charges_positive)
        checks.extend({"page": page, "statement": statement, **check} for check in page_checks)
        latest = {period: column for column, period in enumerate(context["periods"])}
        for metric, row in found.items():
            values = chosen.get(id(row)) or row["options"][0]
            for period, column in latest.items():
                value = values[column]
                if value is None:
                    continue
                note = None
                if metric in EXPENSES:
                    value = -abs(value)
                elif metric == "cost_of_risk" and id(row) not in chosen and charges_positive:
                    value, note = -value, "sign taken from the statement's charge convention"
                observations.append({
                    "metric": metric, "statement": statement, "scope": context["scope"],
                    "period": period.isoformat(), "value": str(Decimal(value) * context["scale"]),
                    "printed": value, "scale": context["scale"], "currency": "TND", "page": page,
                    "raw": row["raw"][:200], "note": note,
                    "status": "VERIFIED" if (metric, column) in verified else "EXTRACTED"})
    return observations, checks


RATIOS = {
    # name: (numerator, denominator, average denominator over two year-ends, sign)
    "roa_pct": ("net_income", "total_assets", True, 1),
    "roe_pct": ("net_income", "equity", True, 1),
    "cost_income_pct": ("operating_expenses", "pnb", False, -1),
    "loans_to_deposits_pct": ("loans", "deposits", False, 1),
    "cost_of_risk_pct": ("cost_of_risk", "loans", True, -1),
}


def ratios(values, period, prior):
    """values: {(metric, period): (Decimal, status)}. Returns the ratios whose operands exist."""
    out = {}
    data = dict(values)
    for when in (period, prior):
        parts = [data.get((m, when)) for m in ("staff_costs", "general_expenses", "depreciation")]
        if all(parts):
            data[("operating_expenses", when)] = (
                sum(p[0] for p in parts), "VERIFIED" if all(p[1] == "VERIFIED" for p in parts) else "EXTRACTED")
    for name, (num, den, average, sign) in RATIOS.items():
        if name == "roe_pct" and data.get(("net_income_group", period)):
            num = "net_income_group"  # consolidated equity excludes minority interests
        n, d = data.get((num, period)), data.get((den, period))
        if not n or not d:
            continue
        denominator, operands = d[0], [n, d]
        if average:
            dp = data.get((den, prior))
            if not dp:
                continue
            denominator, operands = (d[0] + dp[0]) / 2, operands + [dp]
        if denominator == 0:
            continue
        out[name] = {"value": round(sign * n[0] / denominator * 100, 2),
                     "status": "VERIFIED" if all(o[1] == "VERIFIED" for o in operands) else "EXTRACTED",
                     "basis": f"{num} / {'average ' if average else ''}{den}"}
    for name, metric in (("pnb_growth_pct", "pnb"), ("net_income_growth_pct", "net_income")):
        c, p = data.get((metric, period)), data.get((metric, prior))
        if c and p and p[0] > 0:
            out[name] = {"value": round((c[0] / p[0] - 1) * 100, 2),
                         "status": "VERIFIED" if c[1] == p[1] == "VERIFIED" else "EXTRACTED",
                         "basis": f"{metric} {period} / {prior}"}
    return out
