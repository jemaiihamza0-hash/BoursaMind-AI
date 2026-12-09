"""Financial statements of Tunisian issuers from extracted page text, in French and Arabic.

Profiles: banks (BCT / NCT 21 presentation), and companies (NCT 01: industry, distribution,
services, holdings) with the sector lines of leasing companies and insurers. Concepts, their
synonyms and the identities that check them are read from config/financial_concepts.json.

Only figures printed in the statements are returned; nothing is estimated. Each value keeps its
page, raw line, unit and period. Statement lines are read from the right: the last columns are
amounts ("(1 234)" is negative, "-" is nil), possibly preceded by a note reference and followed
by a variation column. When a line can be read in several ways (a bare note glued to an amount,
charges printed without sign) every reading is kept and the accounting identities choose:

- balance sheet: asset lines = total assets, liability lines = total liabilities, equity lines =
  total equity, total assets = total liabilities + equity (+ minority interests);
- income statement: PNB = banking income + banking expenses; PNB + operating lines = operating
  income; operating income + remaining lines = net income.

- companies: total assets = non-current + current assets = total equity and liabilities; total
  liabilities = non-current + current; operating income = operating revenue + expenses; operating
  income + lines = pretax income; pretax income + lines = net income; closing cash = opening +
  change.

A value is VERIFIED when it takes part in an identity that holds exactly, with a single reading,
in its column. Other located values are EXTRACTED. Every statement line is also returned
(line_items), recognised or not, so that no printed figure is dropped.
"""

import itertools
import json
import math
import re
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.config import PROJECT_ROOT

DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")


# Arabic-Indic and Eastern Arabic-Indic digits, Arabic decimal/thousands separators, tatweel.
ARABIC = {**{0x0660 + i: str(i) for i in range(10)}, **{0x06F0 + i: str(i) for i in range(10)},
          0x066B: ",", 0x066C: " ", 0x0640: None}
# Arabic statement codes (BCT presentation): "إيراد 5/عبء 4" is PR5/CH4.
AR_CODE = re.compile(r"(إيراد|ايراد|عبء|عبئ|أصل|اصل|خصم|تعهد|مال ذاتي)\s?(\d{1,2})")
AR_CODES = {"إيراد": "PR", "ايراد": "PR", "عبء": "CH", "عبئ": "CH", "أصل": "AC", "اصل": "AC", "خصم": "PA",
            "تعهد": "HB", "مال ذاتي": "CP"}
ARABIC_TEXT = re.compile(r"[\u0621-\u064a]")
LETTERS = r"[a-z\u0621-\u064a]"
TOTALS = ("total", "مجموع")
RESULTS = ("resultat", "produit net", "نتيج", "النتيج", "الناتج")


def latin_codes(line):
    return AR_CODE.sub(lambda m: f"{AR_CODES[m.group(1)]}{m.group(2)}", line)


PRESENTATION = re.compile(r"[\ufb50-\ufdff\ufe70-\ufefc]")
PERSIAN = {0x06CC: 0x064A, 0x06A9: 0x0643, 0x06C1: 0x0647, 0x06BE: 0x0647}


def normalize(text):
    """Dashes, Arabic digits, presentation-form glyphs ("ﺍﻟﺒﯿﺎﻧﺎﺕ") and spaces made uniform."""
    text = PRESENTATION.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), text).translate(PERSIAN)
    return (text.translate(DASHES).translate(ARABIC).replace("Ɵ", "ti").replace("\xa0", " ").replace(" ", " ")
            .replace("’", "'"))


def fold(text):
    text = unicodedata.normalize("NFKD", normalize(text).lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


CONCEPTS = PROJECT_ROOT / "config" / "financial_concepts.json"


def load_profiles(path=CONCEPTS):
    profiles = json.loads(Path(path).read_text(encoding="utf-8"))["profiles"]
    for profile in profiles.values():
        for spec in profile["concepts"].values():
            spec["pattern"] = re.compile("|".join(f"(?:{pattern})" for pattern in spec["patterns"]))
    return profiles


PROFILES = load_profiles()
# Bank presentation: metric -> (statement, label pattern, BCT code), read by the bank identities.
LINES = {metric: (spec["statement"], spec["pattern"].pattern, spec.get("code"))
         for metric, spec in PROFILES["bank"]["concepts"].items()}
EXPENSES = {metric for profile in PROFILES.values() for metric, spec in profile["concepts"].items()
            if spec.get("expense")}
# A note reference closing a label: "(b.9)", "(R.1)", "(3)", "(note 5)".
LABEL_NOTE = re.compile(r"\s*\((?:notes?\s*)?[a-z]{0,3}[ .-]?\d+(?:[.-]\d+)*\)$")
UNITS = [(r"milliers? de dinars|mille dinars|1[ .]?000 (dt|dinars|tnd)|\bk ?\.? ?tnd\b|\bkdt\b|\bmdt\b"
          r"|milliers de dt|en millier|(الف|الاف|بالاف) (دينار|الدنانير)|(?<![\u0621-\u064a])ا\.\s?د\.\s?ت|الوحد[ةه]\W{0,4}(1 ?000|000 ?1) ?دينار", 1000),
         (r"(دينار|الدنانير) (الف|الاف)(?![ء-ي])", 1000),  # Arabic in visual order
         (r"millions? de dinars|\bmtnd\b|\ben md\b|(مليون|ملايين|بملايين) (دينار|الدنانير)", 1_000_000),
         (r"\ben dinars?( tunisiens?)?\b|\(en dt\)|\ben dt\b|\ben tnd\b|exprimee?s? (en )?(dinars?|tnd|dt)\b|unite ?: ?(en )?dinar|الوحد[ةه]\W{0,4}دينار|بالدينار", 1)]
# The unit a document declares for its statements elsewhere than on the statement page
# ("les états financiers sont présentés en dinar tunisien", "unité : en dinars").
DECLARED_UNITS = [(r"(exprime|presente|libelle)e?s? en (milliers de (dinars|dt|tnd)|kdt|ktnd|mille dinars)", 1000),
                  (r"(exprime|presente|libelle)e?s? en (dinars?|dt|tnd)\b(?! ?(1[ .]?000|000))"
                   r"|unite ?: ?(en )?dinars?\b|monnaie (fonctionnelle|de presentation)[^.]{0,40}dinars?", 1)]
# Amounts printed in dinars with millimes ("5 577 515,245") are read in millimes.
# Groups may be spaced twice or by thin spaces ("21  667 686,323"); a glued minus is the sign.
MILLIMES = re.compile(r"(?<![\d,.])((?<!\S)-)?(\d{1,3}(?:\s+\d{3})*),(\d{3})(?![\d,])")
# A page is in millimes when its grouped amounts carry them ("5 577 515,245"); a few small
# three-decimal figures (earnings per share "1,694") do not make it so.
GROUPED_MILLIMES = re.compile(r"(?<![\d,.])\d{1,3}(?: \d{3})+,\d{3}(?![\d,])")
GROUPED_WHOLE = re.compile(r"(?<![\d,.])\d{1,3}(?: \d{3})+(?![\d,.]| \d)")
COMMA_THOUSANDS = re.compile(r"\d,\d{3},\d{3}")
CODE = re.compile(r"\b(AC|PA|CP|PR|CH|HB)\s?(\d{1,2})(?:\s?[/-]\s?CH\s?(\d{1,2}))?\b")
NOTE = re.compile(r"\(\s*(?:note\s*\d+(?:[-.]\d+)*|\d+(?:[-.]\d+)+)\s*\)|\bnotes?\s+\d+(?:[-.]\d+)*", re.I)
BARE_NOTE = re.compile(r"(?<!\S)(?:[IVX]{1,4}(?:-\d+(?:[-.]\d+)*)?|\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)(?=\s)")
NOISE = re.compile(r"\(?[-+]?\d+(?:[.,]\d+)?\s?%\)?|\(\*+\)|\*|\bn\.?s\.?(?=\s|$)")
# A minus glued to a digit group is a sign; a lone "-" stays a nil amount. "- 5 154 033" (a space
# after the sign) is read both ways and the statement identities decide.
MINUS = re.compile(r"(?<!\S)-(\d{1,3}(?: \d{3})*)(?![\d,.])")
SPACED_MINUS = re.compile(r"(?<!\S)- (\d{1,3}(?: \d{3})+)(?![\d,.])")
VISUAL = re.compile(r"^((?:(?:\(\s*\d[\d\s]*\)|-|\d+)\s+)*(?:\(\s*\d[\d\s]*\)|-|\d+))(\s+)([\u0621-\u064a].*)$")
GROSS = re.compile(r"\bbrut\b.{0,80}\b(amort|provisions?|depreciation|cessions?|retrocessions?)")
TAIL = re.compile(r"(?:(?<=\s)|^)((?:\(\s*\d[\d\s]*\)|-|\d+)(?:\s+(?:\(\s*\d[\d\s]*\)|-|\d+))*)\s*$")
MONTHS = {"janv": 1, "fevr": 2, "fev": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "aout": 8,
          "sept": 9, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
FULL_DATE = re.compile(r"(\d{1,2}) ?[/.-] ?(\d{1,2}) ?[/.-] ?(\d{4})"
                       r"|(\d{1,2}) (janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre"
                       r"|novembre|decembre) (\d{4})"
                       r"|(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})"
                       r"|(\d{1,2}) (جانفي|فيفري|مارس|افريل|ماي|جوان|جويلي[ةه]|اوت|سبتمبر|اكتوبر|نوفمبر|ديسمبر) ?(\d{4})")
AR_MONTHS = {"جانفي": 1, "فيفري": 2, "مارس": 3, "افريل": 4, "ماي": 5, "جوان": 6, "جويلية": 7, "جويليه": 7,
             "اوت": 8, "سبتمبر": 9, "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12}
SHORT_DATE = re.compile(r"\b(janv|fevr?|mars|avr|mai|juin|juil|aout|sept?|oct|nov|dec)\.?[- ]?(\d{4}|\d{2})\b")
# Month names in full ("Décembre 2025"), only for headers spread over several lines: on one line
# they also match a title ("du 1er janvier 2025 au 31 décembre 2025").
MONTH_YEAR = re.compile(r"\b(janv|fevr?|mars|avr|mai|juin|juil|aout|sept?|oct|nov|dec)"
                        r"(?:ier|rier|il|let|embre|obre)?\.?[- ]?(\d{4}|\d{2})\b")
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
            elif match.group(7):
                value = date(int(match.group(7)), int(match.group(8)), int(match.group(9)))
            elif match.group(10):
                value = date(int(match.group(12)), AR_MONTHS[match.group(11)], int(match.group(10)))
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
    lines = normalize(text[:2500]).splitlines()[:60]
    for index, line in enumerate(lines):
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
            # "31/12/2023 publie" / "31/12/2023 retraite" printed under the header line.
            for following in lines[index + 1:index + 4]:
                extra = fold(following)
                dates = list(_full_dates(extra))
                if re.sub(r"[^a-z]|publie|retraite|notes?", "", extra):
                    break
                if dates != found:  # "2025 2024" then "31/12/2025 31/12/2024": the same columns
                    found += dates
            return found[:6], variation
    # No single header line: month-end dates of the short header lines, prose excluded
    # ("Fin Décembre / 2025 / Fin Décembre / 2024" printed over several lines).
    header = fold(" ".join(line for line in normalize(text[:2500]).splitlines()
                           if len(re.sub(r"[^a-z]", "", fold(line))) < 80))
    found = list(dict.fromkeys(_full_dates(header)))
    if len(found) < 2:
        months = list(dict.fromkeys(month_end(int(year) + (2000 if len(year) == 2 else 0), _month(word))
                                    for word, year in MONTH_YEAR.findall(header)))
        if len(months) >= 2:
            found = months
    return found[:6], variation


def declared_unit(pages):
    """The unit the document declares for its statements (notes, headers of other pages), when
    it declares exactly one; None otherwise."""
    scales = {value for _, text in pages for pattern, value in DECLARED_UNITS if re.search(pattern, fold(text))}
    return scales.pop() if len(scales) == 1 else None


PRIMARY_TITLE = re.compile(r"\bbilan\b|etats? (de|des|du) (resultat|flux|engagements)|compte de resultat"
                           r"|flux de tresorerie|الموازن|النتائج|التدفقات")
AR_HEADER = re.compile(r"(ديسمبر|جوان)\s?\d{4}.{0,40}(ديسمبر|جوان)\s?\d{4}")


def page_context(text, closing=None, document_unit=None):
    """closing: the document's closing date (from its identity). Digits printed next to Arabic
    words are often stored in visual order by the PDF ("5202" for 2025), so for an Arabic annual
    statement whose column header carries two unreadable or non-consecutive years, the columns
    are the closing date and the previous year-end; `period_source` records it and the value is
    then corroborated against the previous year's own statement.

    document_unit: the unit the document declares elsewhere, used when a primary statement page
    states none (`unit_source` records it); a note table without a unit may be in another one.
    A page whose grouped amounts carry millimes ("1 234,567") is read in millimes: its scale is
    the unit divided by 1000, so identities stay exact. Only on a page that itself declares
    dinars: elsewhere "1 234,567" may be thousands with three decimals."""
    head = fold(text[:2500])
    scale = next((value for pattern, value in UNITS if re.search(pattern, head)), None)
    unit_source = "page" if scale else None
    if (scale is None and document_unit and PRIMARY_TITLE.search(head[:300])
            and not re.search(r"notes? (aux|sur les|annexes)|^\W*note\s*(n\W{0,2})?\d", head[:200])):
        scale, unit_source = document_unit, "document"
    body = normalize(text)
    grouped = len(GROUPED_MILLIMES.findall(body))
    millimes = (scale == 1 and unit_source == "page" and grouped >= 6
                and grouped >= len(GROUPED_WHOLE.findall(body)) and not COMMA_THOUSANDS.search(body))
    if millimes:
        scale = Decimal(scale) / 1000
    periods, variation = columns(text)
    source = "header"
    if (closing and (closing.month, closing.day) == (12, 31) and ARABIC_TEXT.search(head)
            and AR_HEADER.search(head)
            and not (len(periods) == 2 and periods[0] == closing
                     and periods[1] == date(closing.year - 1, 12, 31))):
        periods, source = [closing, date(closing.year - 1, 12, 31)], "document"
    return {"scale": scale, "periods": periods, "variation": variation, "period_source": source,
            "unit_source": unit_source, "millimes": millimes,
            "scope": "consolidated" if re.search(r"consolid|المجمع", head) else "standalone"}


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


def amounts(line, width, variation, gross=False, trailing_note=False, millimes=False):
    """Possible amount tuples (one value per column) at the end of a line, best first, and the label.
    gross: the table prints gross, depreciation and net for the current period before the prior
    net (assets of an insurer or an industrial company); the net columns are kept when
    gross - depreciation = net. millimes: amounts carry three decimals, read as millimes; each
    amount becomes one token ("105 974 873,371" -> "105974873371"), its comma marking where it
    ends; a short leading group may also be a note number ("29 843 357 465,345"): both are read."""
    body = NOISE.sub(" ", BARE_NOTE.sub(" ", NOTE.sub(" ", CODE.sub(" ", latin_codes(normalize(line)))))).rstrip()
    bodies = [body]
    if millimes:
        def joined(match, note=False):
            sign, groups, millimes = match.group(1), match.group(2).split(), match.group(3)
            if note and len(groups) > 2 and len(groups[0]) <= 2:
                return groups[0] + " " + "".join(groups[1:]) + millimes
            amount = "".join(groups) + millimes
            return f"({amount})" if sign else amount  # "(1066999209)" reads as a negative amount

        first = MILLIMES.search(body)  # a note number can only precede the first amount
        bodies = [MILLIMES.sub(joined, body)]
        if first and not first.group(1) and not body[:first.start()].endswith("("):  # a note is never signed
            bodies.append(body[:first.start()] + joined(first, True) + MILLIMES.sub(joined, body[first.end():]))
    scored, label = {}, None
    variants = []
    for text in bodies:
        text = MINUS.sub(r"(\1)", text)  # "-25 776 609" (sign glued to the amount) is "(25 776 609)"
        variants += [text, SPACED_MINUS.sub(r"(\1)", text)]
    for variant in dict.fromkeys(variants):
        found, text = _amounts(variant, width, variation, gross, trailing_note)
        label = text if label is None else min(label, text, key=len)
        for values, score in found.items():
            if values not in scored or score < scored[values]:
                scored[values] = score
    return sorted(scored, key=scored.get)[:4], label


def _amounts(body, width, variation, gross, trailing_note=False):
    match = TAIL.search(body)
    if not match:
        return {}, body
    slots = []
    for atom in re.findall(r"\(\s*\d[\d\s]*\)|-|\d+", match.group(1))[-16:]:
        slots.append(("-", None) if atom == "-" else
                     ("(", atom.strip("() ").split()) if atom[0] == "(" else ("d", atom))
    scored = {}
    extras = (0, 1) if variation and width == 2 else (0, 2) if gross and width == 2 else (0,)
    for reading in _readings(slots):
        for note in (0, 1):
            marker = reading[-1] if trailing_note else reading[0]
            if note and not (type(marker) is int and 0 < abs(marker) < 1000):  # "12" or "(3)"
                continue
            rest = (reading[:-1] if trailing_note else reading[1:]) if note else reading
            for extra in extras:
                if len(rest) != width + extra:
                    continue
                values = rest[:width]
                score = _spread(values) + 0.6 * note
                if extra == 1:
                    current, prior, change = (v or 0 for v in rest)
                    if current - prior != change:
                        continue
                    score -= 2
                elif extra == 2:
                    brut, depreciation, net, prior = (v or 0 for v in rest)
                    if abs(brut) - abs(depreciation) != abs(net):
                        continue
                    values, score = (rest[2], rest[3]), _spread((rest[2], rest[3])) + 0.6 * note - 2
                if values not in scored or score < scored[values]:
                    scored[values] = score
    return scored, body[:match.start()]


def canonical_code(match):
    if not match:
        return None
    code = f"{match.group(1)}{int(match.group(2))}"
    return f"{code}/CH{int(match.group(3))}" if match.group(3) else code


def parse_page(text, page, closing=None, document_unit=None):
    """Statement rows: label, NCT code and the possible amount readings. The intermediate
    management balances (soldes intermédiaires de gestion) print three blocks of columns side by
    side on each line and restate the income statement: they are not read."""
    context = page_context(text, closing, document_unit)
    width = len(context["periods"])
    if context["scale"] is None or width < 2 or "soldes intermediaires de gestion" in fold(text[:300]):
        return context, []
    rows, pending, pending_code = [], "", None
    gross = bool(GROSS.search(fold(text[:2500])))
    for raw in normalize(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        code = canonical_code(CODE.search(latin_codes(line)))
        visual = VISUAL.match(line)
        if visual:  # stored in visual order: the amounts lead and are in the header's (visual) order
            line = f"{visual.group(3)} {visual.group(1)}"
        options, label = amounts(line, width, context["variation"], gross, trailing_note=bool(visual),
                                 millimes=context["millimes"])
        label = re.sub(r"^[\s\-:.]+", "", label).strip()
        if not options:
            pending, pending_code = (pending + " " + label).strip()[-200:], pending_code or code
            continue
        if not re.search(LETTERS + "{4}", fold(label)):
            label = pending
        elif pending_code and not code:
            label = pending + " " + label
        rows.append({"label": LABEL_NOTE.sub("", fold(label)), "code": code or pending_code, "options": options,
                     "raw": line, "page": page})
        pending, pending_code = "", None
    return context, rows


def match_concepts(rows, concepts):
    """The first row whose label names the concept; failing that, the row carrying the concept's
    usual code, unless its label names another concept (issuers do not all number lines alike).
    An Arabic label may be stored in visual order, its words reversed: both orders are read."""
    def readings(row):
        label = row["label"]
        return (label, " ".join(reversed(label.split()))) if ARABIC_TEXT.search(label) else (label,)

    def says(spec, row):
        return any(spec["pattern"].search(text) for text in readings(row))

    def named(row):
        return any(says(spec, row) for spec in concepts.values())

    found = {}
    for metric, spec in concepts.items():
        row = (next((r for r in rows if says(spec, r)), None)
               or next((r for r in rows if spec.get("code") and r["code"] == spec["code"] and not named(r)), None))
        if row:
            found[metric] = row
    return found


def match_metrics(rows):
    return match_concepts(rows, PROFILES["bank"]["concepts"])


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
    if re.match(r"total (des )?charges|مجموع اعباء", label) or re.fullmatch(r"CH\d+", code):
        # A charge printed with its minus sign is already negative.
        return [option for option in dict.fromkeys(row["options"] + flipped)
                if all((v or 0) <= 0 for v in option)] or flipped
    if label.startswith(TOTALS + RESULTS) or re.fullmatch(r"PR\d+", code):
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

    def run(name, total, parts, members, alternative=None):
        """alternative: other parts to try when the first ones do not add up."""
        parts = [part for part in parts if part is not total]
        if not total or not parts:
            return
        choice, held = solve([total] + parts, width, options)
        if not held and alternative:
            others = [part for part in alternative if part is not total]
            if others and others != parts:
                choice, held = solve([total] + others, width, options)
        checks.append({"identity": name, "holds": bool(held), "columns": list(held)})
        if choice:
            chosen.update(choice)
            involved = {id(total)} | {id(part) for part in parts}
            verified.update((metric, column) for metric, row in found.items()
                            if id(row) in involved and metric in members for column in held)

    def section(start, end, prefix, coded=True):
        span = [r for r in rows[(rows.index(start) + 1 if start else 0):rows.index(end)]
                if not r["label"].startswith(TOTALS)]
        if coded and sum(1 for r in rows if r["code"]) >= 3:
            return [r for r in span if r["code"] and r["code"].startswith(prefix)]
        return [r for r in span if not re.match(r"^[a-h][-)]\s|^- ", r["raw"])]

    def between(start, end):
        return [r for r in rows[rows.index(start) + 1:rows.index(end)]
                if not r["label"].startswith(TOTALS + RESULTS)]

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
            # Some issuers code only part of the equity lines (retained earnings, net income uncoded).
            run("equity lines = total equity", equity, section(liabilities, equity, "CP"), {"equity"},
                section(liabilities, equity, "CP", coded=False))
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
            minority = [r for r in rows[rows.index(net) + 1:rows.index(group)] if re.search(LINES["minority_interests"][1], r["label"])]
            if len(minority) == 1:
                # The minority share is printed with either sign; the identity decides.
                share = minority[0]
                saved = share["options"]
                share["options"] = list(dict.fromkeys(saved + [tuple(-v if v else v for v in o) for o in saved]))
                run("net income - minority interests = group net income", group, [net, share],
                    {"net_income_group", "net_income"})
                share["options"] = saved
    return chosen, verified, checks


def profile_of(pages):
    """bank, insurance or leasing when the statements carry their sector lines, else company.
    Insurers number their lines AC/PA too, so their own lines are looked for before the BCT
    codes that otherwise mark a bank."""
    raw = " ".join(latin_codes(normalize(text)) for _, text in pages)
    text = fold(raw)
    for name in ("bank", "insurance"):
        if any(phrase in text for phrase in PROFILES[name]["detect"]):
            return name
    if len({match.group(0) for match in CODE.finditer(raw) if match.group(1) in ("AC", "PA", "CP")}) >= 3:
        return "bank"
    if any(phrase in text for phrase in PROFILES["leasing"]["detect"]):
        return "leasing"
    return "company"


def concepts_of(profile):
    """Concepts read for a profile: the bank presentation, or company statements plus the
    sector's own lines."""
    if profile == "bank":
        return PROFILES["bank"]["concepts"]
    merged = dict(PROFILES["company"]["concepts"])
    if profile != "company":
        merged.update(PROFILES[profile]["concepts"])
    return merged


def verify_declared(rows, found, width, charges_positive, identities):
    """The identities declared in the concept dictionary (totals and chains)."""
    chosen, verified, checks = {}, set(), []

    def options(row):
        return [chosen[id(row)]] if id(row) in chosen else signed_options(row, charges_positive)

    def run(name, total, parts, members):
        parts = [part for part in parts if part is not total]
        if not parts:
            return
        choice, held = solve([total] + parts, width, options)
        checks.append({"identity": name, "holds": bool(held), "columns": list(held)})
        if choice:
            chosen.update(choice)
            involved = {id(total)} | {id(part) for part in parts}
            verified.update((metric, column) for metric, row in found.items()
                            if id(row) in involved and metric in members for column in held)

    for identity in identities:
        if "chain" in identity:
            start, end = (found.get(metric) for metric in identity["chain"])
            if start and end and rows.index(end) > rows.index(start):
                between = [r for r in rows[rows.index(start) + 1:rows.index(end)]
                           if not r["label"].startswith(TOTALS + RESULTS)]
                run(identity["name"], end, [start] + between, set(identity["chain"]))
            continue
        total, parts = found.get(identity["total"]), []
        for name in identity["parts"]:
            row = found.get(name.rstrip("?"))
            if row:
                parts.append(row)
            elif not name.endswith("?"):
                total = None
        if total:
            run(identity["name"], total, parts, {identity["total"]} | {n.rstrip("?") for n in identity["parts"]})
    return chosen, verified, checks


def stored_scale(scale):
    """Scale as stored (SQLite, JSON): an integer, or the millime fraction."""
    return int(scale) if scale >= 1 else float(scale)


def statement_observations(pages, closing=None, profile=None, line_items=None, document_unit=None):
    """pages: list of (page_number, text); closing: the document's closing date when its identity
    gives one; profile: bank, insurance, leasing or company (detected when omitted);
    document_unit: the unit the document declares (see declared_unit). Returns observations and
    identity checks; every statement line is appended to `line_items`."""
    observations, checks = [], []
    profile = profile or profile_of(pages)
    concepts = concepts_of(profile)
    for page, text in pages:
        context, rows = parse_page(text, page, closing, document_unit)
        width = len(context["periods"])
        first = lambda row: row["options"][0][0] or 0
        if profile == "bank":
            found = match_metrics(rows)
            statement = statement_type(found)
            if statement:
                found = {m: r for m, r in found.items() if LINES[m][0] == statement}
                charges_positive = (first(found["banking_expenses"]) > 0 if "banking_expenses" in found
                                    else any(re.fullmatch(r"CH\d+", r["code"] or "") and first(r) > 0 for r in rows))
                chosen, verified, page_checks = verify(statement, rows, found, width, charges_positive)
            else:
                found, chosen, verified, page_checks, charges_positive = {}, {}, set(), [], False
        else:
            found = match_concepts(rows, concepts)
            expenses = found.get("operating_expenses")
            charges_positive = bool(expenses) and first(expenses) > 0
            chosen, verified, page_checks = verify_declared(
                rows, found, width, charges_positive, PROFILES["company"]["identities"])
        statements = sorted({concepts[metric]["statement"] for metric in found})
        checks.extend({"page": page, "statement": "+".join(statements), **check} for check in page_checks)
        latest = {period: column for column, period in enumerate(context["periods"])}
        metric_of = {id(row): metric for metric, row in found.items()}
        for row in rows:
            values = chosen.get(id(row)) or row["options"][0]
            metric = metric_of.get(id(row))
            for period, column in latest.items():
                value = values[column]
                if value is None:
                    continue
                if line_items is not None:
                    line_items.append({"page": page, "label": row["label"], "code": row["code"],
                                       "raw": row["raw"][:200], "period": period.isoformat(),
                                       "value": str(Decimal(value) * context["scale"]) if context["scale"] else None,
                                       "printed": value, "scale": stored_scale(context["scale"]), "metric": metric,
                                       "scope": context["scope"], "profile": profile})
                if not metric:
                    continue
                note = "unit declared elsewhere in the document" if context["unit_source"] == "document" else None
                if metric in EXPENSES:
                    value = -abs(value)
                elif metric == "cost_of_risk" and id(row) not in chosen and charges_positive:
                    value, note = -value, "; ".join(filter(None, (note, "sign taken from the statement's charge convention")))
                observations.append({
                    "metric": metric, "statement": concepts[metric]["statement"], "scope": context["scope"],
                    "period": period.isoformat(), "value": str(Decimal(value) * context["scale"]),
                    "printed": value, "scale": stored_scale(context["scale"]), "currency": "TND", "page": page,
                    "raw": row["raw"][:200], "note": note, "period_source": context["period_source"],
                    "profile": profile,
                    "status": "VERIFIED" if (metric, column) in verified else "EXTRACTED"})
    return observations, checks


RATIOS = {
    # name: (numerator, denominator, average denominator over two year-ends, sign); "_x" ratios
    # are multiples, the others percentages. A ratio is computed only when its operands exist.
    "roa_pct": ("net_income", "total_assets", True, 1),
    "roe_pct": ("net_income", "equity", True, 1),
    "cost_income_pct": ("bank_operating_expenses", "pnb", False, -1),
    "loans_to_deposits_pct": ("loans", "deposits", False, 1),
    "cost_of_risk_pct": ("cost_of_risk", "loans", True, -1),
    "net_margin_pct": ("net_income", "revenue", False, 1),
    "operating_margin_pct": ("operating_income", "revenue", False, 1),
    "equity_to_assets_pct": ("equity", "total_assets", False, 1),
    "current_ratio_x": ("current_assets", "current_liabilities", False, 1),
    "debt_to_equity_x": ("total_liabilities", "equity", False, 1),
    "loss_ratio_pct": ("claims_incurred", "earned_premiums", False, -1),
}
GROWTH = ("pnb", "net_income", "revenue", "total_assets", "gross_written_premiums", "leasing_revenue")


def ratios(values, period, prior):
    """values: {(metric, period): (Decimal, status)}. Returns the ratios whose operands exist."""
    out = {}
    data = dict(values)
    for when in (period, prior):
        parts = [data.get((m, when)) for m in ("staff_costs", "general_expenses", "depreciation")]
        if all(parts):
            data[("bank_operating_expenses", when)] = (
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
        out[name] = {"value": round(sign * n[0] / denominator * (1 if name.endswith("_x") else 100), 2),
                     "status": "VERIFIED" if all(o[1] == "VERIFIED" for o in operands) else "EXTRACTED",
                     "basis": f"{num} / {'average ' if average else ''}{den}"}
    for name, metric in ((f"{metric}_growth_pct", metric) for metric in GROWTH):
        c, p = data.get((metric, period)), data.get((metric, prior))
        if c and p and p[0] > 0:
            out[name] = {"value": round((c[0] / p[0] - 1) * 100, 2),
                         "status": "VERIFIED" if c[1] == p[1] == "VERIFIED" else "EXTRACTED",
                         "basis": f"{metric} {period} / {prior}"}
    return out
