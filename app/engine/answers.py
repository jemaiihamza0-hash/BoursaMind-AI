"""Answers to figure questions from the Financial Engine, not from the language model.

A question that names an issuer and an indicator ("PNB de la BIAT en 2025", "ROE of Attijari",
"النتيجة الصافية لبنك تونس العربي الدولي 2024") is answered with the figure stored in
collector_financials.sqlite: printed value and unit, status (VERIFIED when the accounting
identities hold), source document and page, and the printed line itself as citation. Ratios,
year-on-year changes and comparisons are computed by the engine (Decimal arithmetic). The model
never computes nor recalls a figure; when the engine has none, the caller falls back to the
documentary answer, which only quotes numbers present in its cited passages.

The words naming indicators in questions (FR/EN/AR) live in config/financial_concepts.json
("questions").
"""

import json
import re
from decimal import Decimal

from app.engine.statements import CONCEPTS, fold

QUESTIONS = json.loads(CONCEPTS.read_text(encoding="utf-8"))["questions"]
METRIC_TERMS = {name: [re.compile(p) for p in patterns] for name, patterns in QUESTIONS["metrics"].items()}
RATIO_TERMS = {name: [re.compile(p) for p in patterns] for name, patterns in QUESTIONS["ratios"].items()}
GROWTH_TERMS = re.compile("|".join(QUESTIONS["growth"]))
COMPARE_TERMS = re.compile("|".join(QUESTIONS["compare"]))
CONSOLIDATED_TERMS = re.compile("|".join(QUESTIONS["consolidated"]))
ENGLISH = re.compile(r"\b(what|which|how|the|of|for|show|give|was|were|is|are|does|did)\b")  # not "compare": French too

NAMES = {
    "fr": {"pnb": "le produit net bancaire", "net_income": "le résultat net", "net_income_group":
           "le résultat net part du groupe", "total_assets": "le total du bilan", "equity": "les capitaux propres",
           "deposits": "les dépôts de la clientèle", "loans": "les créances sur la clientèle",
           "cost_of_risk": "le coût du risque", "operating_income": "le résultat d'exploitation",
           "pretax_income": "le résultat avant impôt", "revenue": "le chiffre d'affaires",
           "staff_costs": "les charges de personnel", "gross_written_premiums": "les primes émises",
           "earned_premiums": "les primes acquises", "claims_incurred": "la charge de sinistres",
           "leasing_revenue": "les revenus de leasing", "total_liabilities": "le total du passif",
           "roe_pct": "le ROE", "roa_pct": "le ROA", "cost_income_pct": "le coefficient d'exploitation",
           "loans_to_deposits_pct": "le ratio crédits/dépôts", "net_margin_pct": "la marge nette",
           "operating_margin_pct": "la marge d'exploitation", "loss_ratio_pct": "le ratio de sinistralité",
           "debt_to_equity_x": "le ratio d'endettement", "current_ratio_x": "la liquidité générale",
           "equity_to_assets_pct": "le ratio capitaux propres/total bilan",
           "cost_of_risk_pct": "le taux du coût du risque", "operating_revenue": "le total des produits d'exploitation",
           "operating_expenses": "le total des charges d'exploitation", "banking_income": "les produits d'exploitation bancaire",
           "banking_expenses": "les charges d'exploitation bancaire", "general_expenses": "les charges générales d'exploitation",
           "depreciation": "les dotations aux amortissements", "income_tax": "l'impôt sur les bénéfices",
           "financial_expenses": "les charges financières", "minority_interests": "les intérêts minoritaires",
           "non_current_assets": "les actifs non courants", "current_assets": "les actifs courants",
           "non_current_liabilities": "les passifs non courants", "current_liabilities": "les passifs courants",
           "total_equity_and_liabilities": "le total des capitaux propres et passifs", "cash": "les liquidités",
           "cash_end": "la trésorerie de clôture", "technical_provisions": "les provisions techniques",
           "technical_result_non_life": "le résultat technique non-vie", "technical_result_life": "le résultat technique vie",
           "net_leasing_income": "le produit net de leasing", "leasing_receivables": "les créances de leasing"},
    "en": {"pnb": "net banking income", "net_income": "net income", "net_income_group": "net income (group share)",
           "total_assets": "total assets", "equity": "equity", "deposits": "customer deposits",
           "loans": "customer loans", "cost_of_risk": "cost of risk", "operating_income": "operating income",
           "pretax_income": "profit before tax", "revenue": "revenue", "staff_costs": "staff costs",
           "gross_written_premiums": "gross written premiums", "earned_premiums": "earned premiums",
           "claims_incurred": "claims incurred", "leasing_revenue": "leasing revenue",
           "total_liabilities": "total liabilities", "roe_pct": "ROE", "roa_pct": "ROA",
           "cost_income_pct": "cost-to-income ratio", "loans_to_deposits_pct": "loans-to-deposits ratio",
           "net_margin_pct": "net margin", "operating_margin_pct": "operating margin", "loss_ratio_pct": "loss ratio",
           "debt_to_equity_x": "debt-to-equity", "current_ratio_x": "current ratio",
           "equity_to_assets_pct": "equity-to-assets ratio", "cost_of_risk_pct": "cost-of-risk rate",
           "operating_revenue": "total operating revenue", "operating_expenses": "total operating expenses",
           "banking_income": "banking operating income", "banking_expenses": "banking operating expenses",
           "general_expenses": "general operating expenses", "depreciation": "depreciation and amortisation",
           "income_tax": "income tax", "financial_expenses": "financial expenses",
           "minority_interests": "minority interests", "non_current_assets": "non-current assets",
           "current_assets": "current assets", "non_current_liabilities": "non-current liabilities",
           "current_liabilities": "current liabilities", "total_equity_and_liabilities": "total equity and liabilities",
           "cash": "cash and cash equivalents", "cash_end": "closing cash", "technical_provisions": "technical provisions",
           "net_leasing_income": "net leasing income", "leasing_receivables": "leasing receivables"},
    "ar": {"pnb": "الناتج البنكي الصافي", "net_income": "النتيجة الصافية", "net_income_group": "النتيجة الصافية (حصة المجمع)",
           "total_assets": "مجموع الأصول", "equity": "الأموال الذاتية", "deposits": "ودائع الحرفاء",
           "loans": "مستحقات على الحرفاء", "cost_of_risk": "كلفة المخاطر", "operating_income": "نتيجة الاستغلال",
           "revenue": "رقم المعاملات", "staff_costs": "أعباء الأعوان", "gross_written_premiums": "الأقساط الصادرة",
           "total_liabilities": "مجموع الخصوم", "roe_pct": "مردودية الأموال الذاتية", "roa_pct": "مردودية الأصول",
           "cost_income_pct": "معامل الاستغلال", "net_margin_pct": "الهامش الصافي",
           "operating_revenue": "مجموع إيرادات الاستغلال", "banking_income": "إيرادات الاستغلال البنكي",
           "banking_expenses": "أعباء الاستغلال البنكي", "pretax_income": "النتيجة قبل الضريبة"},
}
UNITS = {"fr": {1: "dinars", 1000: "milliers de dinars (mDT)", 1_000_000: "millions de dinars"},
         "en": {1: "TND", 1000: "thousand TND", 1_000_000: "million TND"},
         "ar": {1: "دينار", 1000: "ألف دينار", 1_000_000: "مليون دينار"}}
STATUS = {"fr": {"VERIFIED": "valeur vérifiée par les identités comptables", "EXTRACTED": "valeur extraite, non recoupée"},
          "en": {"VERIFIED": "verified by the accounting identities", "EXTRACTED": "extracted, not cross-checked"},
          "ar": {"VERIFIED": "قيمة مُتحقَّق منها بالمعادلات المحاسبية", "EXTRACTED": "قيمة مستخرجة غير مُتحقَّق منها"}}
SCOPES = {"fr": {"standalone": "états individuels", "consolidated": "états consolidés"},
          "en": {"standalone": "standalone statements", "consolidated": "consolidated statements"},
          "ar": {"standalone": "القوائم الفردية", "consolidated": "القوائم المجمعة"}}


def language(question):
    if re.search(r"[؀-ۿ]", question):
        return "ar"
    return "en" if ENGLISH.search(question.lower()) else "fr"


def _longest(terms, text):
    """Indicators named in the text; a match inside a longer one ("résultat net" inside
    "résultat net part du groupe") does not count."""
    spans = []
    for name, patterns in terms.items():
        for pattern in patterns:
            for match in pattern.finditer(text):
                spans.append((match.start(), match.end(), name))
    spans.sort(key=lambda span: (span[0] - span[1], span[0]))
    taken, found = [], []
    for start, end, name in spans:
        if any(start < other_end and other_start < end for other_start, other_end in taken):
            continue
        taken.append((start, end))
        if name not in found:
            found.append(name)
    return found


def requested(question):
    """(metrics, ratios, growth, compare, consolidated) named in a question."""
    text = fold(question)
    ratios = _longest(RATIO_TERMS, text)
    for name in ratios:  # "coût du risque" inside "taux du coût du risque" is the ratio
        for pattern in RATIO_TERMS[name]:
            text = pattern.sub(" ", text)
    return (_longest(METRIC_TERMS, text), ratios, bool(GROWTH_TERMS.search(text)),
            bool(COMPARE_TERMS.search(text)), bool(CONSOLIDATED_TERMS.search(text)))


def _amount(value, lang):
    return f"{value:,}".replace(",", " ") if lang != "en" else f"{value:,}"


def _printed(figure, lang):
    """The figure as printed, with its unit. Amounts printed with millimes keep their three
    decimals ("843 357 465,345 dinars")."""
    if figure["scale"] < 1:
        units, millimes = divmod(abs(int(figure["printed"])), 1000)
        sign = "-" if int(figure["printed"]) < 0 else ""
        mark = "." if lang == "en" else ","
        return f"{sign}{_amount(units, lang)}{mark}{millimes:03d}", UNITS[lang][1]
    return _amount(figure["printed"], lang), UNITS[lang].get(figure["scale"], f"x{figure['scale']} TND")


CONTESTED = {"fr": "contredite par un autre document vérifié, exclue des ratios",
             "en": "contradicted by another verified document, excluded from ratios",
             "ar": "تناقضها وثيقة أخرى مُتحقَّق منها، مستبعدة من النسب"}


def _date(period, lang):
    year, month, day = period.split("-")
    return f"{year}-{month}-{day}" if lang == "en" else f"{day}/{month}/{year}"


def _name(key, lang):
    return NAMES[lang].get(key) or NAMES["en"].get(key) or key.replace("_", " ")


def _citation(issuer, figure):
    return {"issuer": issuer, "source": figure["source"], "document": figure["document"],
            "version": figure["version"], "page": figure["page"], "status": figure["status"], "text": figure["raw"]}


def _figure_sentence(issuer_name, key, figure, period, scope, lang, prior=None, prior_period=None):
    value, unit = _printed(figure, lang)
    status = STATUS[lang][figure["status"]]
    if figure.get("contested"):
        status += {"ar": "، "}.get(lang, ", ") + CONTESTED[lang]
    when, where = _date(period, lang), SCOPES[lang][scope]
    if lang == "en":
        text = f"{_name(key, lang).capitalize()} of {issuer_name} at {when} ({where}): {value} {unit} ({status})"
    elif lang == "ar":
        text = f"{_name(key, lang)} لـ{issuer_name} في {when} ({where}): {value} {unit} ({status})"
    else:
        text = f"{_name(key, lang).capitalize()} de {issuer_name} au {when} ({where}) : {value} {unit} ({status})"
    if prior:
        change = None
        if prior["value"] > 0:
            change = (Decimal(str(figure["value"])) / Decimal(str(prior["value"])) - 1) * 100
        before = " ".join(_printed(prior, lang))
        shift = f"{change:+.2f} %".replace(".", "," if lang == "fr" else ".") if change is not None else ""
        text += {"fr": f", contre {before} au {_date(prior_period, lang)}" + (f" ({shift})" if shift else ""),
                 "en": f", against {before} at {_date(prior_period, lang)}" + (f" ({shift})" if shift else ""),
                 "ar": f"، مقابل {before} في {_date(prior_period, lang)}" + (f" ({shift})" if shift else "")}[lang]
    return text + "."


def _ratio_sentence(issuer_name, key, ratio, period, scope, lang):
    unit = "x" if key.endswith("_x") else " %"
    value = f"{ratio['value']:.2f}"
    if lang == "fr":
        value = value.replace(".", ",")
    status = STATUS[lang][ratio["status"]]
    when, where = _date(period, lang), SCOPES[lang][scope]
    computed = {"fr": "calculé par le moteur financier", "en": "computed by the financial engine",
                "ar": "محسوب بواسطة المحرك المالي"}[lang]
    if lang == "en":
        return f"{_name(key, lang)} of {issuer_name} at {when} ({where}): {value}{unit} ({ratio['basis']}; {computed}; {status})."
    if lang == "ar":
        return f"{_name(key, lang)} لـ{issuer_name} في {when} ({where}): {value}{unit} ({ratio['basis']}؛ {computed}؛ {status})."
    return f"{_name(key, lang).capitalize()} de {issuer_name} au {when} ({where}) : {value}{unit} ({ratio['basis']} ; {computed} ; {status})."


def _profile(store, issuer, year, consolidated):
    """The issuer's profile for the year in the scope asked, or in the other scope when the asked
    one is empty (the answer states the scope)."""
    scopes = ("consolidated", "standalone") if consolidated else ("standalone", "consolidated")
    profile = None
    for scope in scopes:
        profile = store.profile(issuer, str(year) if year else None, scope)
        if profile["status"] == "ok":
            return profile
    return profile


def financial_answer(store, question, issuers, years):
    """A computed answer, or None when the question names no issuer or indicator the engine
    holds (the caller then answers from the documents)."""
    if not issuers:
        return None
    metrics, ratio_names, growth, compare, consolidated = requested(question)
    if not metrics and not ratio_names:
        return None
    lang = language(question)
    year = max(years) if years else None
    sentences, citations, figures, missing = [], [], [], []
    profiles = [_profile(store, code, year, consolidated) for code in issuers]
    for profile in profiles:
        code = profile["issuer"]
        if profile["status"] != "ok":
            missing += [{"issuer": code, "indicator": key, "reason": "no figure for this period"}
                        for key in metrics + ratio_names]
            continue
        period, scope = profile["period"], profile["scope"]
        for key in metrics:
            figure = profile["metrics"].get(key)
            if not figure:
                missing.append({"issuer": code, "indicator": key, "reason": "not printed or not recognised"})
                continue
            prior = profile["prior_metrics"].get(key) if growth else None
            sentences.append(_figure_sentence(profile["name"], key, figure, period, scope, lang, prior,
                                              profile["prior_period"]))
            figures.append({"issuer": code, "indicator": key, "period": period, "scope": scope, **figure})
            citations.append(_citation(code, figure))
            if prior:
                citations.append(_citation(code, prior))
        for key in ratio_names:
            ratio = profile["ratios"].get(key)
            if not ratio:
                missing.append({"issuer": code, "indicator": key, "reason": "operands not verified for this period"})
                continue
            sentences.append(_ratio_sentence(profile["name"], key, ratio, period, scope, lang))
            figures.append({"issuer": code, "indicator": key, "period": period, "scope": scope, **ratio})
            for operand in re.findall(r"[a-z_]+", ratio["basis"]):
                for figure in (profile["metrics"].get(operand), profile["prior_metrics"].get(operand)):
                    if figure:
                        citations.append(_citation(code, figure))
    if not figures:
        return None
    ranking = None
    if (compare or len(issuers) > 1) and len({f["issuer"] for f in figures}) > 1:
        key = (metrics + ratio_names)[0]
        same = [f for f in figures if f["indicator"] == key]
        if len({f["period"] for f in same}) == 1 and len(same) > 1:
            ranking = [f["issuer"] for f in sorted(same, key=lambda f: f["value"], reverse=True)]
            sentences.append({"fr": f"Classement ({_name(key, lang)}) : {' > '.join(ranking)}.",
                              "en": f"Ranking ({_name(key, lang)}): {' > '.join(ranking)}.",
                              "ar": f"الترتيب ({_name(key, lang)}): {' > '.join(ranking)}."}[lang])
        elif len({f["period"] for f in same}) > 1:
            sentences.append({"fr": "Les périodes diffèrent : pas de classement.",
                              "en": "Periods differ: no ranking.", "ar": "الفترات مختلفة: لا ترتيب."}[lang])
    unique = list({(c["document"], c["page"]): c for c in citations}.values())
    return {"status": "computed_answer", "method": "financial_engine", "language": lang,
            "answer": " ".join(sentences), "figures": figures, "ranking": ranking, "missing": missing,
            "citations": unique}
