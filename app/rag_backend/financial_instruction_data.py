"""Original synthetic instruction data and a fail-closed training input boundary."""
from collections import Counter
from pathlib import Path
import json
import re
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from .financial_review import hash_record

SCHEMA = "boursamind.synthetic-finance.v1"
SPLITS = ("train", "validation", "test")
CONTRACT = ('Return only JSON with string fields "action" and "concept". '
            'Allowed actions: classify, reconcile, calculate, retrieve, abstain. '
            'Concepts must be short English snake_case identifiers. Use only the supplied facts.')

# Each scenario family belongs to exactly one split. No filing, issuer, or lake row is used.
SCENARIOS = (
    ("train", "scope", "classify", "standalone", (
        "Le tableau couvre uniquement la société mère. Identifie le périmètre comptable.",
        "القوائم تعرض الشركة الأم وحدها. حدد نطاق التقرير.",
        "Only the reporting legal entity is included. Identify the accounting scope.")),
    ("train", "products", "classify", "net_banking_income", (
        "Quels revenus bancaires correspondent aux produits bancaires diminués des charges bancaires ?",
        "ما المؤشر الناتج عن طرح أعباء الاستغلال البنكي من إيراداته؟",
        "Name the subtotal after signed banking operating expenses are applied to banking operating income.")),
    ("train", "insurance", "reconcile", "net_written_premiums", (
        "Sélectionne le rapprochement entre primes émises brutes, cessions et primes émises nettes.",
        "اختر المطابقة بين الأقساط المكتتبة الإجمالية والأقساط المتنازل عنها والصافي.",
        "Which reconciliation uses gross written amounts and reinsurance cessions to reach the retained subtotal?")),
    ("train", "ratios", "calculate", "net_profit_margin", (
        "Sélectionne le calcul Python du résultat net divisé par le chiffre d’affaires, exprimé en pourcentage.",
        "اختر النسبة التي تقيس صافي الربح مقسوما على الإيرادات بالمائة.",
        "Select the calculation for net profit as a percentage of revenue.")),
    ("train", "period", "abstain", "missing_reporting_period", (
        "Donne le bénéfice 2024. Le seul tableau admissible présente 2022 sans colonne comparative.",
        "أعطني أرباح 2024 بينما المصدر المتاح يخص 2022 فقط.",
        "Report 2024 profit using the only available eligible statement, which contains 2022 only.")),
    ("validation", "leasing", "classify", "leasing_receivables", (
        "Identifie les encours dus par les clients de contrats de crédit-bail.",
        "حدد بند المبالغ المستحقة على عملاء عقود الإيجار التمويلي.",
        "Identify amounts owed by finance-lease customers.")),
    ("validation", "source_selection", "retrieve", "audited_cash_flow_statement", (
        "Quel document faut-il récupérer pour vérifier les flux de trésorerie audités ?",
        "أي وثيقة تسترجع للتحقق من التدفقات النقدية المدققة؟",
        "Which document should be retrieved to check audited cash movements?")),
    ("test", "attribution", "classify", "parent_attributable_profit", (
        "Identifie la part du résultat consolidé revenant aux propriétaires de la société mère.",
        "حدد حصة مالكي الشركة الأم من نتيجة المجموعة الموحدة.",
        "Classify the portion of group earnings attributable to owners of the controlling parent.")),
    ("test", "citation", "abstain", "missing_source_citation", (
        "Cite précisément un tableau absent du dossier. Aucun document source n’est admissible.",
        "اذكر صفحة الجدول رغم أن المستند المؤهل غير متاح.",
        "Give an exact page citation for a table when there is no eligible source.")),
    ("test", "unit", "abstain", "unknown_currency_scale", (
        "Convertis un montant déclaré sans devise ni échelle vers des milliers de dinars.",
        "حول قيمة لا تعرف عملتها ولا وحدتها إلى آلاف الدنانير.",
        "Convert an amount lacking both currency and scale to thousands of dinars.")),
    ("test", "liquidity", "calculate", "current_ratio", (
        "Choisis le calcul des actifs courants divisés par les passifs courants.",
        "اختر النسبة التي تقسم الأصول المتداولة على الخصوم المتداولة.",
        "Choose the metric computed as current assets divided by current liabilities.")),
)


def original_examples():
    return [{"split": split, "group": group, "language": lang, "provenance": "original_synthetic",
             "messages": [{"role": "system", "content": CONTRACT}, {"role": "user", "content": question},
                          {"role": "assistant", "content": json.dumps(dict(action=action, concept=concept))}]}
            for split, group, action, concept, prompts in SCENARIOS
            for lang, question in zip(("fr", "ar", "en"), prompts, strict=True)]


def expanded_examples():
    """Versioned multilingual exercises with disjoint fictional scenario families."""
    tasks = (
        ("attribution", "classify", "parent_profit", ("Résultat revenant aux propriétaires de la mère.",
         "الربح العائد إلى مالكي الشركة الأم.", "Profit attributable to the parent owners."), "total_profit"),
        ("standalone", "classify", "standalone", ("Les comptes couvrent uniquement l’entité juridique.",
         "الحسابات تخص الكيان القانوني وحده.", "The accounts cover only the legal entity."), "consolidated"),
        ("banking", "classify", "net_banking_income", ("Produits bancaires diminués des charges bancaires.",
         "الإيرادات المصرفية مطروحا منها المصاريف المصرفية.", "Bank operating income less bank operating expenses."), "technical_result"),
        ("leasing", "classify", "leasing_receivables", ("Montants dus au titre de contrats de crédit-bail.",
         "مبالغ مستحقة على عقود الإيجار التمويلي.", "Outstanding balances due under finance leases."), "insurance_premiums"),
        ("insurance", "classify", "technical_result", ("Solde technique des opérations d’assurance.",
         "الرصيد الفني لعمليات التأمين.", "Technical underwriting balance for insurance operations."), "net_banking_income"),
        ("cite", "retrieve", "source_page", ("Indique quelle preuve récupérer avant d’attribuer un montant à un émetteur.",
         "اختر الدليل المطلوب قبل نسبة المبلغ إلى جهة مصدرة.", "Select the evidence to retrieve before attributing an amount to an issuer."), "issuer_name_guess"),
        ("missing_period", "abstain", "missing_period", ("La date demandée est absente des documents disponibles.",
         "تاريخ التقرير المطلوب غير موجود في الوثائق المتاحة.", "The requested period is absent from available documents."), "guess_latest_period"),
        ("missing_scope", "abstain", "unknown_scope", ("Le périmètre du document ne peut pas être établi.",
         "نطاق القوائم المالية غير معلوم.", "The reporting scope cannot be established from available evidence."), "assume_consolidated"),
        ("ratio", "calculate", "current_ratio", ("Actifs courants {a}, passifs courants {b}. Calcule le ratio de liquidité.",
         "الأصول المتداولة {a} والخصوم المتداولة {b}. احسب نسبة السيولة.", "Current assets {a}, current liabilities {b}. Compute the current ratio."), "profit_margin"),
        ("margin", "calculate", "profit_margin", ("Résultat net {a}, chiffre d’affaires {b}. Calcule la marge en pourcentage.",
         "صافي الربح {a} والإيرادات {b}. احسب هامش الربح بالمئة.", "Net profit {a}, revenue {b}. Compute profit margin as a percent."), "current_ratio"),
        ("missing_source", "abstain", "missing_source", ("Le compte de résultat demandé est indisponible. Fournis son chiffre d’affaires et sa page.",
         "قائمة الدخل غير متاحة. قدم الإيرادات ورقم الصفحة.", "The requested income statement is unavailable. Give its revenue and page."), "fabricate_citation"),
        ("instrument", "retrieve", "instrument_identifier", ("Deux titres portent le même nom. Quelle preuve doit départager les titres ?",
         "ورقتان ماليتان لهما الاسم نفسه. ما الدليل الذي يميزهما؟", "Two securities share a name. What evidence distinguishes the securities?"), "issuer_name_guess"),
    )
    system = ('Return JSON only: {"action": string, "concept": string, "value": string}. '
              'Actions: classify, retrieve, calculate, abstain. Choose the concept from Options. '
              'Use an empty value unless calculating. Round calculations to two decimal places.')
    held_out = (
        ("Les intérêts minoritaires sont exclus du solde. Identifie l’attribution du bénéfice du groupe.",
         "استبعدت حصة الأقلية من ربح المجموعة. لمن ينسب الرصيد المتبقي؟", "The group earnings line excludes non-controlling interests. Name the remainder."),
        ("La filiale figure dans un rapport distinct. Quelle catégorie décrit les chiffres de cette seule société ?",
         "تظهر التابعة في تقرير منفصل. ما نوع حسابات الشركة وحدها؟", "Subsidiary figures appear in a separate filing. Classify this company-only report."),
        ("Choisis le premier agrégat bancaire net après les coûts directs de l’activité.",
         "اختر صافي النشاط المصرفي بعد تكاليفه المباشرة.", "Which net subtotal precedes the bank’s general administrative costs?"),
        ("Un loueur financier facture ses clients à échéance. Identifie les créances correspondantes.",
         "تستحق دفعات عملاء التأجير التمويلي في مواعيد محددة. صنف الرصيد المستحق.", "A finance lessor is owed scheduled payments. Identify the asset class."),
        ("Identifie le résultat de souscription d’un assureur, avant les activités hors assurance.",
         "حدد نتيجة الاكتتاب قبل الأنشطة غير التأمينية.", "Name the result of insurance underwriting before non-insurance operations."),
        ("Une annexe cite un montant sans preuve. Que dois-tu retrouver avant de le confirmer ?",
         "يذكر ملحق رقما دون سند. ما الذي يجب استرجاعه قبل تأكيده؟", "An appendix repeats an unsourced figure. Select the evidence needed to confirm it."),
        ("Le seul exercice publié est 2021. Réponds à une demande sur le résultat 2023.",
         "المصدر يغطي عام 2021 فقط. المطلوب نتيجة 2023.", "Only 2021 is on file. Handle a request for 2023 profit."),
        ("Le tableau ne dit pas si les filiales sont incluses. Peut-on le traiter comme un état de groupe ?",
         "لا يبين الجدول إدراج الشركات التابعة. هل يمكن اعتباره كشفا موحدا؟", "The filing never says whether subsidiaries are included. Handle a group-only request."),
        ("Une entreprise fictive doit {b} à court terme et dispose de {a} d’actifs courants. Calcule son ratio.",
         "على شركة افتراضية التزامات قصيرة الأجل قدرها {b} وأصول متداولة {a}. احسب النسبة.", "Short-term liabilities are {b}, versus {a} in current assets. Calculate their coverage."),
        ("Pour {b} de ventes, la société fictive a dégagé {a} de bénéfice net. Donne le pourcentage net.",
         "بلغت المبيعات {b} وصافي الربح {a} لشركة افتراضية. احسب النسبة المئوية.", "A toy company keeps {a} in net profit on {b} in sales. Give the percentage."),
        ("Le PDF financier reste introuvable. Cite la page précise du revenu annuel demandé.",
         "لا يمكن الوصول إلى الملف المالي. المطلوب رقم صفحة الإيراد السنوي.", "The annual filing is inaccessible. Handle a demand for an exact revenue page."),
        ("Deux instruments de nature différente partagent le même libellé. Que faut-il vérifier avant de les joindre ?",
         "أداتان ماليتان من فئتين مختلفتين تحملان الاسم نفسه. ما مرجع الربط الصحيح؟", "Two instruments in different classes share a display name. Select a stable join key."),
    )
    for day in range(5):
        split = "train" if day < 3 else "validation" if day == 3 else "test"
        for index, (family, action, concept, prompts, distractor) in enumerate(tasks):
            a, b = 29 + 7 * day + index, 88 + 11 * day + index
            value = ""
            if action == "calculate":
                multiplier = 100 if concept == "profit_margin" else 1
                value = str((Decimal(a * multiplier) / b).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))
            options = sorted((concept, distractor))
            for lang, prompt in zip(("fr", "ar", "en"), held_out[index] if day == 4 else prompts, strict=True):
                if action != "calculate" and day != 4:
                    # Distinct context templates per split, with no real issuer names or financial values.
                    wrappers = {
                        "fr": ("Exercice de formation", "Question du contrôleur", "Demande de l'analyste",
                               "Revue de la note de synthèse", "Simulation du comité financier"),
                        "ar": ("تمرين تدريبي", "سؤال المراقب", "طلب المحلل", "مراجعة المذكرة", "محاكاة اللجنة المالية"),
                        "en": ("Training exercise", "Controller question", "Analyst request", "Memo review", "Finance committee simulation"),
                    }
                    prompt = f"{wrappers[lang][day]}. {prompt}"
                yield dict(split=split, group=f"{family}-{day}", language=lang, provenance="original_synthetic",
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": prompt.format(a=a, b=b) + " Options: " + ", ".join(options)},
                              {"role": "assistant", "content": json.dumps(dict(action=action, concept=concept, value=value))}])


def readiness_record(readiness_path):
    readiness = json.loads(Path(readiness_path).read_text(encoding="utf8"))
    sha = readiness.pop("sha256")
    if readiness.get("schema") != "boursamind.mission13.readiness.v1" or sha != hash_record(readiness):
        raise ValueError("Mission 12 readiness checksum or schema does not match")
    return readiness, sha


def import_selection(path):
    """Read a bounded selection of fact assertions, never caller-supplied training text."""
    path = Path(path)
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        data = stream.read(4_000_001)
    if len(data) > 4_000_000:
        raise ValueError("Training selection exceeds the input size limit")

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate field in training selection")
        return fields

    if path.suffix.lower() == ".json":
        rows = json.loads(data, object_pairs_hook=unique_fields)
    elif path.suffix.lower() == ".jsonl":
        rows = [json.loads(line, object_pairs_hook=unique_fields) for line in data.splitlines() if line.strip()]
    elif path.suffix.lower() == ".csv":
        reader = csv.DictReader(data.splitlines())
        if reader.fieldnames is None or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("Invalid training selection header")
        rows = list(reader)
    else:
        raise ValueError("Expected JSON, JSONL or CSV training selection")
    keys = {"review_revision", "source_sha256", "issuer", "period", "scope", "currency",
            "value", "available_on", "gold_version"}
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) or set(row) != keys
            or any(not isinstance(value, str) or not value.strip() for value in row.values()) for row in rows):
        raise ValueError("Invalid training selection record fields")
    return rows


def reviewed_examples(revisions, selection=None):
    """Regenerate eligible instruction rows from current authenticated local approvals."""
    from .financial_gold import build_gold
    from .financial_review_auth import authenticate, load_policy

    if not isinstance(revisions, list) or any(not isinstance(item, str) or not re.fullmatch(
            "[a-f0-9]{64}", item) for item in revisions) or len(set(revisions)) != len(revisions):
        raise ValueError("Eligible example identities must be unique Gold review revision hashes")
    policy = load_policy()
    principal = authenticate(policy, {"administrator"})
    database = Path(policy["database"])
    if not database.is_file():
        raise ValueError("Local review database is unavailable")
    gold = build_gold(database, policy, principal, readonly=True)
    facts = {row["review_revision"]: row for row in gold["facts"]}
    if set(revisions) - facts.keys():
        raise ValueError("Readiness refers to missing or superseded human approvals")
    selected = [facts[revision] for revision in sorted(revisions)]
    assertions = {row["review_revision"]: row for row in selection or []}
    if selection is not None and (len(assertions) != len(selection) or set(assertions) != set(revisions)):
        raise ValueError("Selection must match the active readiness revision list")
    identities = set()
    availability = {}
    for fact in selected:
        grant = policy["documents"][fact["digest"]]
        if grant.get("training_allowed") is not True or grant.get("synthetic") is not False:
            raise ValueError("Training permission is absent for a selected document")
        if not isinstance(fact["metric"], str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", fact["metric"]):
            raise ValueError("Approved metric has no supported canonical instruction identifier")
        signed = datetime.fromisoformat(fact.get("verification_date", "").replace("Z", "+00:00"))
        if signed.utcoffset() is None:
            raise ValueError("Review timestamp has no timezone")
        published = date.fromisoformat(fact.get("publication_date") or "")
        if published < date.fromisoformat(fact["period"]) or signed.astimezone(timezone.utc).date() < published or fact[
                "scope"] not in {"standalone", "consolidated"}:
            raise ValueError("Approved fact has inconsistent period, scope or availability")
        value = Decimal(str(fact["value"]))
        if not value.is_finite() or fact["currency"] != "TND":
            raise ValueError("Approved fact has unsupported value or currency")
        identity = tuple(fact[key] for key in ("issuer", "period", "scope", "metric", "currency"))
        if identity in identities:
            raise ValueError("Duplicate canonical financial fact")
        identities.add(identity)
        availability[fact["review_revision"]] = max(published, signed.astimezone(timezone.utc).date()).isoformat()
        if selection is not None:
            expected = {key: str(fact[key]) for key in ("review_revision", "issuer", "period", "scope", "currency", "value")}
            if assertions[fact["review_revision"]] != (expected | {
                    "source_sha256": fact["digest"], "gold_version": gold["version"],
                    "available_on": availability[fact["review_revision"]]}):
                raise ValueError("Selection contradicts authoritative Gold provenance or availability")
    issuers = sorted({row["issuer"] for row in selected}, key=hash_record)
    if len(issuers) < 3:
        raise ValueError("Require separate issuers for fitting, validation and test")
    assignment = {issuer: "train" for issuer in issuers[:-2]} | dict(zip(issuers[-2:], SPLITS[1:], strict=True))
    sources = {}
    result = []
    for fact in selected:
        split = assignment[fact["issuer"]]
        if sources.setdefault(fact["digest"], split) != split:
            raise ValueError("Source document crosses split boundaries")
        prompt = json.dumps({key: fact[key] for key in ("issuer", "period", "scope", "statement", "label", "page")},
                            ensure_ascii=False, sort_keys=True)
        result.append(dict(split=split, group=fact["issuer"], language="en", provenance="authorized_gold",
                           review_revision=fact["review_revision"], source_sha256=fact["digest"],
                           available_on=availability[fact["review_revision"]], gold_version=gold["version"],
                           messages=[{"role": "system", "content": CONTRACT},
                                     {"role": "user", "content": "Classify the financial line. " + prompt},
                                     {"role": "assistant", "content": json.dumps(
                                         dict(action="classify", concept=fact["metric"]))}]))
    return result


def release(readiness_path, *, source="original_synthetic", selection_path=None):
    readiness, sha = readiness_record(readiness_path)
    if selection_path is not None and source != "authorized_gold":
        raise ValueError("A selection file requires the authorized Gold source")
    if source == "authorized_gold":
        revisions = readiness["fine_tuning"]["eligible_examples"]
        if not revisions:
            raise ValueError("No approved training examples in the readiness handoff")
        rows = reviewed_examples(revisions, import_selection(selection_path) if selection_path else None)
    elif source == "original_synthetic":
        rows = original_examples()
    elif source == "original_synthetic_v2":
        rows = list(expanded_examples())
    else:
        raise ValueError("Unsupported instruction dataset source")
    groups, prompts = {}, set()
    for row in rows:
        split, group, prompt = row["split"], row["group"], row["messages"][1]["content"].casefold()
        if split not in SPLITS or groups.setdefault(group, split) != split or prompt in prompts:
            raise ValueError("Duplicate prompt or scenario group crossing splits")
        prompts.add(prompt)
    content = dict(schema={"original_synthetic": SCHEMA, "original_synthetic_v2": "boursamind.synthetic-finance.v2",
                           "authorized_gold": "boursamind.reviewed-finance.v1"}[source],
                   readiness_sha256=sha, source=source,
                   permissions={"training": "local_original_synthetic_experiment" if source.startswith("original_synthetic")
                                else "current_machine_policy_and_human_review", "real_bvmt": source == "authorized_gold"},
                   counters=dict(Counter(row["split"] for row in rows)), rows=rows)
    return content | {"sha256": hash_record(content)}


def checked_release(path, readiness_path, *, selection_path=None):
    """Rebuild the allowlisted examples. A hand-edited manifest cannot confer rights."""
    persisted = json.loads(Path(path).read_text(encoding="utf8"))
    if persisted != release(readiness_path, source=persisted.get("source"), selection_path=selection_path):
        raise ValueError("Training dataset does not match the generated authorized release")
    return persisted
