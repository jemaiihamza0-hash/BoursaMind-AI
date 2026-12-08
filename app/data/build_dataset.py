"""Build the frozen multilingual V2 corpus from original hypothetical cases."""

import argparse
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRAINING_DIR = ROOT / "data" / "training"
LANGUAGES = ("en", "fr", "ar")
SPLITS = ("train", "validation", "test")
PREFIX = ("Hypothetical case. ", "Cas fictif. ", "حالة افتراضية. ")
INSTRUCTIONS = (
    "Use only the case evidence and answer in English. ",
    "Utilisez uniquement les éléments du cas et répondez en français. ",
    "استخدم أدلة الحالة فقط وأجب بالعربية. ",
)
SCHEMAS = {
    "calculation": {"status": "answer", "value": "number", "unit": "string", "explanation": "localized string"},
    "abstention": {"status": "insufficient_data", "missing": "localized string", "next_step": "localized string"},
    "analysis": "Localized plain text grounded in the prompt",
}
FORMATS = {
    "calculation": (
        "Return JSON only with status='answer', numeric value, unit and explanation with the formula and evidence.",
        "Retournez uniquement un JSON avec status='answer', value numérique, unit et explanation indiquant la formule et les données.",
        "أعد JSON فقط بالمفاتيح status بقيمة answer وvalue رقمية وunit وexplanation تتضمن الصيغة والأدلة.",
    ),
    "abstention": (
        "Return JSON only with status='insufficient_data', missing and next_step.",
        "Retournez uniquement un JSON avec status='insufficient_data', missing et next_step.",
        "أعد JSON فقط بالمفاتيح status بقيمة insufficient_data وmissing وnext_step.",
    ),
    "analysis": (
        "Answer in plain text and distinguish evidence from inference.",
        "Répondez en texte simple et distinguez les faits des déductions.",
        "أجب بنص عادي وميّز بين الأدلة والاستنتاجات.",
    ),
}

# Each case is independently authored. Translations share one frozen split.
# Calculation keys are manually authored and checked against exact arithmetic.
CASES = (
    ("supplier-accrual", "train", "accounting", "analysis",
     ("A supplier delivered maintenance before closing. The invoice arrived after closing. How should the completed work be reflected?",
      "Un fournisseur a réalisé la maintenance avant la clôture. La facture est arrivée après. Comment comptabiliser la prestation réalisée ?",
      "أنجز المورد الصيانة قبل الإقفال ووصلت الفاتورة بعده. كيف تُعالج الخدمة المنجزة؟"),
     ("Recognize a maintenance expense and an accrued liability at closing if the amount can be reliably estimated. Receipt of the invoice alone does not determine the expense period.",
      "Constater une charge de maintenance et une dette à la clôture si le montant peut être estimé de façon fiable. La réception de la facture ne détermine pas à elle seule la période de la charge.",
      "يُثبت مصروف صيانة والتزام مستحق عند الإقفال إذا أمكن تقدير المبلغ بشكل موثوق. لا يحدد وصول الفاتورة وحده فترة المصروف.")),
    ("internal-balances", "train", "statement_scope", "analysis",
     ("The parent shows a receivable from its controlled subsidiary. The subsidiary shows the matching payable. Explain their treatment in separate and group accounts.",
      "La mère présente une créance sur sa filiale contrôlée, qui présente la dette correspondante. Expliquez le traitement dans les comptes individuels et du groupe.",
      "تُظهر الشركة الأم ذمة مدينة على تابعتها الخاضعة للسيطرة، وتُظهر التابعة الالتزام المقابل. اشرح المعالجة في القوائم المنفصلة وقوائم المجموعة."),
     ("The balances remain in each entity's separate accounts. Eliminate the matching intragroup receivable and payable on consolidation because the group has no claim against itself.",
      "Les soldes restent dans les comptes individuels. En consolidation, éliminer la créance et la dette intragroupe correspondantes : le groupe ne détient pas de créance sur lui-même.",
      "تبقى الأرصدة في القوائم المنفصلة لكل منشأة. عند التوحيد تُستبعد الذمة المدينة والدائنة المتقابلتان لأن المجموعة لا تملك حقًا على نفسها.")),
    ("quick-assets", "train", "ratios", "calculation",
     ("Cash, liquid short-term investments and net receivables are {a}, {b} and {c}. Current liabilities are {d}. Compute the quick ratio using only those liquid assets.",
      "La trésorerie, les placements liquides à court terme et les créances nettes valent {a}, {b} et {c}. Le passif courant vaut {d}. Calculez le ratio de liquidité réduite avec ces seuls actifs.",
      "يبلغ النقد والاستثمارات القصيرة السائلة وصافي الذمم المدينة {a} و{b} و{c}. الخصوم المتداولة {d}. احسب نسبة السيولة السريعة باستخدام هذه الأصول فقط."),
     ("Add the three liquid asset balances and divide by current liabilities.", "Additionner les trois actifs liquides et diviser par le passif courant.", "اجمع أرصدة الأصول السائلة الثلاثة واقسمها على الخصوم المتداولة."),
     (24, 12, 54, 120), "(a+b+c)/d", "0.75", "ratio"),
    ("bank-funding", "train", "banking", "analysis",
     ("A bank receives a customer's demand deposit. Explain whose asset it is and whose liability it is.",
      "Une banque reçoit un dépôt à vue d'un client. Pour qui constitue-t-il un actif et pour qui un passif ?",
      "يتلقى بنك وديعة تحت الطلب من عميل. لمن تمثل أصلًا ولمن تمثل التزامًا؟"),
     ("The customer's claim on the bank is an asset for the customer and a repayment obligation for the bank.",
      "La créance sur la banque constitue un actif pour le client et une obligation de remboursement pour la banque.",
      "حق العميل على البنك أصل للعميل والتزام بالسداد على البنك.")),
    ("period-bridge", "train", "statement_comparison", "calculation",
     ("Operating cash flow was {a} last period and {b} this period, in TND thousands. Both statements cover the same scope and duration. Compute the absolute change.",
      "Le flux de trésorerie d'exploitation est passé de {a} à {b} milliers de TND, à périmètre et durée identiques. Calculez la variation absolue.",
      "بلغ التدفق النقدي التشغيلي {a} في الفترة السابقة و{b} في الحالية بآلاف الدنانير التونسية، مع تطابق النطاق والمدة. احسب التغير المطلق."),
     ("Subtract the prior period from the current period.", "Soustraire le montant précédent du montant courant.", "اطرح مبلغ الفترة السابقة من مبلغ الفترة الحالية."),
     (460, 315), "b-a", "-145", "TND_thousand"),
    ("cash-divergence", "train", "company_analysis", "analysis",
     ("Profit increased while operating cash flow declined and receivables rose. What is plausible and what would you inspect?",
      "Le résultat augmente alors que le flux opérationnel baisse et que les créances progressent. Quelle hypothèse examiner et avec quelles pièces ?",
      "ارتفع الربح بينما انخفض التدفق التشغيلي وزادت الذمم المدينة. ما التفسير المحتمل وما الذي تفحصه؟"),
     ("Slower collections could contribute to the divergence. Check ageing, subsequent receipts and the operating cash-flow reconciliation before attributing the whole decline to receivables.",
      "Un ralentissement des encaissements pourrait contribuer à l'écart. Examiner l'ancienneté, les encaissements ultérieurs et le rapprochement des flux avant d'attribuer toute la baisse aux créances.",
      "قد يسهم بطء التحصيل في التباين. افحص أعمار الذمم والتحصيل اللاحق وتسوية التدفق التشغيلي قبل نسبة كامل الانخفاض إلى الذمم.")),
    ("repair-network", "train", "swot", "analysis",
     ("A distributor has its own repair network. Its internal records show recurring technician vacancies. A competing repair provider has announced local expansion. Classify the evidence in a SWOT.",
      "Un distributeur dispose de son propre réseau de réparation. Ses relevés signalent des postes de techniciens régulièrement vacants. Un réparateur concurrent annonce une expansion locale. Classez ces éléments dans une SWOT.",
      "يملك موزع شبكة صيانة خاصة، وتظهر سجلاته شواغر متكررة للفنيين. أعلن منافس في الصيانة توسعًا محليًا. صنّف الأدلة ضمن SWOT."),
     ("Strength: owned repair network. Weakness: persistent vacancies. Threat: announced competitive expansion, with uncertain effects. There is no supported external opportunity in the case.",
      "Force : réseau propre. Faiblesse : postes durablement vacants. Menace : expansion concurrente annoncée, aux effets incertains. Aucune opportunité externe n'est étayée.",
      "القوة: شبكة صيانة مملوكة. الضعف: شواغر مستمرة. التهديد: التوسع التنافسي المعلن مع أثر غير مؤكد. لا توجد فرصة خارجية مدعومة في الحالة.")),
    ("port-proposal", "train", "pestel", "analysis",
     ("A hypothetical port authority is consulting on shore-power rules for ships. The proposal is unpublished in final form. Identify PESTEL factors and implications for a terminal operator.",
      "Une autorité portuaire fictive consulte sur l'alimentation électrique à quai. Le texte définitif n'est pas publié. Identifiez les facteurs PESTEL et leurs implications pour un terminal.",
      "تتشاور سلطة ميناء افتراضية بشأن تزويد السفن بالكهرباء عند الرصيف. لم يُنشر النص النهائي. حدّد عوامل PESTEL وآثارها على مشغّل المحطة."),
     ("Legal: possible future obligations, contingent on the final rule. Environmental: potential reduction in local emissions. Technological: compatibility and grid capacity need review. The case does not establish costs or implementation dates.",
      "Juridique : obligations éventuelles selon le texte final. Environnemental : baisse possible des émissions locales. Technologique : compatibilité et capacité du réseau à examiner. Les coûts et délais restent inconnus.",
      "قانوني: التزامات محتملة تتوقف على النص النهائي. بيئي: احتمال خفض الانبعاثات المحلية. تقني: يلزم فحص التوافق وسعة الشبكة. التكاليف والمواعيد غير معلومة.")),
    ("customer-default", "train", "financial_risk", "analysis",
     ("A major customer disputes invoices and has missed a scheduled payment. Identify the risk and propose evidence-based controls.",
      "Un client important conteste des factures et a manqué une échéance. Identifiez le risque et proposez des contrôles fondés sur les éléments disponibles.",
      "يعترض عميل رئيسي على فواتير وتخلّف عن دفعة مجدولة. حدّد الخطر واقترح ضوابط تستند إلى الأدلة."),
     ("Credit and concentration risk have increased. Confirm disputed amounts, obtain a repayment plan and review exposure limits. The facts do not establish the final loss.",
      "Les risques de crédit et de concentration augmentent. Confirmer les montants contestés, obtenir un plan de paiement et revoir les limites d'exposition. La perte finale n'est pas établie.",
      "ارتفعت مخاطر الائتمان والتركيز. تحقّق من المبالغ المتنازع عليها واطلب خطة سداد وراجع حدود التعرض. لم تتحدد الخسارة النهائية.")),
    ("discounted-project", "train", "investment", "calculation",
     ("A project costs {a} now and pays {b} at year-end with no terminal value. The annual discount rate is {c}%. Compute NPV in TND.",
      "Un projet coûte {a} aujourd'hui et rapporte {b} en fin d'année, sans valeur terminale. Le taux d'actualisation annuel est de {c} %. Calculez la VAN en TND.",
      "يكلف المشروع {a} الآن ويدفع {b} في نهاية السنة بلا قيمة نهائية. معدل الخصم السنوي {c}٪. احسب صافي القيمة الحالية بالدينار التونسي."),
     ("Discount the year-end cash flow and subtract the initial cost.", "Actualiser le flux de fin d'année et déduire le coût initial.", "اخصم التدفق في نهاية السنة ثم اطرح التكلفة الابتدائية."),
     (1000, 1155, 10), "b/(1+c/100)-a", "50", "TND"),
    ("evidence-memo", "train", "financial_reporting", "analysis",
     ("Write a brief board note. Exhibit A states that operating cash flow declined. Exhibit B states that inventory increased. Neither exhibit explains the cause.",
      "Rédigez une courte note au conseil. La pièce A indique une baisse du flux opérationnel. La pièce B signale une hausse des stocks. Aucune ne précise la cause.",
      "اكتب مذكرة موجزة للمجلس. يذكر المستند A تراجع التدفق التشغيلي ويذكر المستند B ارتفاع المخزون. لا يوضح أي منهما السبب."),
     ("Finding: operating cash flow fell (Exhibit A) while inventory rose (Exhibit B). Inventory absorption is a hypothesis. Request the cash-flow reconciliation and an inventory ageing breakdown.",
      "Constat : le flux opérationnel recule (pièce A) et les stocks augmentent (pièce B). L'absorption de trésorerie par les stocks reste une hypothèse. Demander le rapprochement des flux et l'ancienneté des stocks.",
      "النتيجة: انخفض التدفق التشغيلي (المستند A) وزاد المخزون (المستند B). استهلاك المخزون للنقد فرضية. اطلب تسوية التدفقات وتحليل أعمار المخزون.")),
    ("undefined-yield", "train", "uncertainty", "abstention",
     ("A bond term sheet gives its coupon and maturity but omits its purchase price. Can you calculate the buyer's yield to maturity?",
      "Une fiche obligataire donne le coupon et l'échéance mais omet le prix d'achat. Pouvez-vous calculer le rendement actuariel de l'acheteur ?",
      "تعرض نشرة سند القسيمة والاستحقاق لكنها لا تذكر سعر الشراء. هل يمكن حساب عائد المشتري حتى الاستحقاق؟"),
     (("Purchase price and settlement terms.", "Obtain the settlement price and dated cash-flow schedule."),
      ("Prix d'achat et modalités de règlement.", "Obtenir le prix de règlement et l'échéancier daté des flux."),
      ("سعر الشراء وشروط التسوية.", "اطلب سعر التسوية والجدول المؤرخ للتدفقات."))),
    ("asset-sale", "validation", "accounting", "calculation",
     ("Equipment with carrying amount {a} is sold for net proceeds {b}. Compute the disposal gain or loss in TND.",
      "Un équipement de valeur comptable {a} est cédé pour un produit net de {b}. Calculez le résultat de cession en TND.",
      "بيع معدّ ذو قيمة دفترية {a} بصافي متحصلات {b}. احسب ربح أو خسارة الاستبعاد بالدينار التونسي."),
     ("Net proceeds less carrying amount give a loss.", "Le produit net moins la valeur comptable donne une perte.", "طرح القيمة الدفترية من صافي المتحصلات يعطي خسارة."),
     (780, 640), "b-a", "-140", "TND"),
    ("adjusted-comparative", "validation", "statement_comparison", "analysis",
     ("A company restated prior-year expenses. Its current report provides both originally published and restated prior figures. Which comparison is appropriate?",
      "Une société a retraité les charges de l'exercice précédent. Le rapport courant présente les chiffres antérieurs publiés et retraités. Quelle comparaison utiliser ?",
      "أعادت شركة عرض مصروفات السنة السابقة. يعرض التقرير الحالي الأرقام السابقة الأصلية والمعاد عرضها. ما المقارنة المناسبة؟"),
     ("Use the restated comparative if it aligns the accounting basis. Label it and explain the restatement and any remaining differences in scope or treatment.",
      "Utiliser le comparatif retraité s'il aligne les bases comptables. Le signaler et expliquer le retraitement ainsi que les écarts résiduels de périmètre ou de traitement.",
      "استخدم المقارن المعاد عرضه إذا وحّد الأساس المحاسبي. بيّن ذلك واشرح إعادة العرض وأي فروق متبقية في النطاق أو المعالجة.")),
    ("operating-leverage", "validation", "financial_risk", "calculation",
     ("Sales are {a} units. Contribution per unit is {b} TND and fixed costs are {c} TND. Estimate operating profit if volume drops by {d}%, holding the other inputs constant.",
      "Les ventes sont de {a} unités. La marge sur coût variable unitaire est de {b} TND et les coûts fixes de {c} TND. Calculez le résultat d'exploitation si le volume baisse de {d} %, toutes choses égales par ailleurs.",
      "المبيعات {a} وحدة وهامش المساهمة للوحدة {b} دنانير والتكاليف الثابتة {c} دينار. احسب الربح التشغيلي إذا انخفض الحجم {d}٪ مع ثبات المدخلات الأخرى."),
     ("Apply the volume shock before deducting fixed costs.", "Appliquer la baisse de volume avant de déduire les coûts fixes.", "طبّق انخفاض الحجم قبل خصم التكاليف الثابتة."),
     (2400, 7, 11500, 25), "a*(1-d/100)*b-c", "1100", "TND"),
    ("covenant-definition", "validation", "uncertainty", "abstention",
     ("A lender's summary mentions an EBITDA covenant but gives neither its contractual definition nor its threshold. Can you conclude compliance?",
      "Un résumé bancaire mentionne un covenant d'EBITDA sans définition contractuelle ni seuil. Peut-on conclure au respect de cette clause ?",
      "يذكر ملخص المقرض تعهدًا متعلقًا بـ EBITDA دون تعريفه التعاقدي أو حده. هل يمكن الجزم بالامتثال؟"),
     (("Contractual measure, threshold and applicable inputs.", "Request the signed terms and reconcile the applicable inputs."),
      ("Mesure contractuelle, seuil et données applicables.", "Demander la convention signée et rapprocher les données applicables."),
      ("المقياس التعاقدي والحد والمدخلات المعتمدة.", "اطلب العقد الموقّع وطابق المدخلات المعتمدة."))),
    ("cash-interest-income", "test", "banking", "calculation",
     ("A bank reports interest income of {a} and interest expense of {b}, both in TND thousands. Determine net interest income before provisions and fees.",
      "Une banque présente des produits d'intérêts de {a} et des charges d'intérêts de {b}, en milliers de TND. Déterminez le revenu net d'intérêts avant provisions et commissions.",
      "أبلغ بنك عن إيرادات فوائد {a} ومصروفات فوائد {b} بآلاف الدنانير التونسية. احسب صافي إيرادات الفوائد قبل المخصصات والعمولات."),
     ("Deduct interest expense from interest income.", "Déduire les charges d'intérêts des produits d'intérêts.", "اطرح مصروفات الفوائد من إيرادات الفوائد."),
     (890, 375), "a-b", "515", "TND_thousand"),
    ("acquisition-timing", "test", "statement_scope", "analysis",
     ("A group obtained control of a business partway through the current period. Why might the reported revenue comparison overstate underlying growth?",
      "Un groupe a obtenu le contrôle d'une entreprise en cours d'exercice. Pourquoi la comparaison des chiffres d'affaires publiés peut-elle surestimer la croissance sous-jacente ?",
      "حصلت مجموعة على السيطرة على منشأة خلال الفترة الحالية. لماذا قد تبالغ مقارنة الإيرادات المعلنة في تقدير النمو الأساسي؟"),
     ("The current consolidated period can include acquired revenue after control began, while the prior period excludes that business. Request a like-for-like bridge to isolate the scope effect.",
      "L'exercice courant peut inclure le chiffre d'affaires acquis après la prise de contrôle, absent du comparatif. Demander un rapprochement à périmètre comparable pour isoler cet effet.",
      "قد تشمل الفترة الحالية الموحدة إيرادات المنشأة منذ بدء السيطرة، بينما تستبعدها الفترة السابقة. اطلب تسوية على نطاق متماثل لعزل أثر التغير في النطاق.")),
    ("supplier-evidence", "test", "financial_reporting", "analysis",
     ("Draft a credit committee note. Exhibit C shows that overdue trade payables increased. Exhibit D lists unused bank lines but does not say whether they are committed.",
      "Rédigez une note au comité de crédit. La pièce C montre une hausse des dettes fournisseurs échues. La pièce D liste des lignes bancaires inutilisées sans préciser si elles sont confirmées.",
      "اكتب مذكرة للجنة الائتمان. يوضح المستند C ارتفاع مستحقات الموردين المتأخرة. يسرد المستند D تسهيلات مصرفية غير مسحوبة دون بيان ما إذا كانت ملزمة للبنك."),
     ("Overdue supplier obligations rose (Exhibit C), indicating possible liquidity pressure. Unused lines are listed (Exhibit D); their availability is unconfirmed. Obtain facility agreements and a short-term cash forecast before treating those lines as liquidity.",
      "Les dettes fournisseurs échues augmentent (pièce C), ce qui suggère une pression de liquidité. Des lignes inutilisées figurent en pièce D ; leur disponibilité reste à confirmer. Obtenir les contrats et une prévision de trésorerie à court terme.",
      "ارتفعت مستحقات الموردين المتأخرة (المستند C)، مما يشير إلى ضغط محتمل على السيولة. يسرد المستند D تسهيلات غير مسحوبة لم يتأكد توفرها. اطلب عقود التسهيلات وتوقعًا نقديًا قصير الأجل.")),
    ("zero-equity", "test", "uncertainty", "abstention",
     ("Financial debt is positive and book equity is zero. Report the debt-to-book-equity ratio if it can be defined.",
      "La dette financière est positive et les capitaux propres comptables sont nuls. Donnez le ratio dette sur capitaux propres comptables s'il est défini.",
      "الدين المالي موجب وحقوق الملكية الدفترية صفر. اذكر نسبة الدين إلى حقوق الملكية الدفترية إذا كانت معرّفة."),
     (("A nonzero denominator; the reported equity is zero.", "Report the ratio as undefined and assess debt capacity with relevant cash-flow measures."),
      ("Un dénominateur non nul ; les capitaux propres publiés sont nuls.", "Indiquer que le ratio est indéfini et examiner la capacité de remboursement avec des données de flux."),
      ("مقام غير صفري؛ حقوق الملكية المعلنة صفر.", "اذكر أن النسبة غير معرّفة وقيّم القدرة على السداد بمقاييس التدفق النقدي المناسبة."))),
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def build_rows(cases=CASES):
    rows = []
    checks = 0
    groups = set()
    for group, split, task, schema, prompts, answers, *calculation in cases:
        require(group not in groups and split in SPLITS, f"Invalid group: {group}")
        require(len(prompts) == len(answers) == len(LANGUAGES), f"Incomplete translations: {group}")
        groups.add(group)
        for i, language in enumerate(LANGUAGES):
            prompt, answer = prompts[i], answers[i]
            if schema == "calculation":
                operands, formula, expected, unit = calculation
                names = "abcd"[:len(operands)]
                values = dict(zip(names, operands))
                prompt = prompt.format(**values)
                # Only fixed, internal arithmetic expressions are evaluated.
                exact = eval(formula, {"__builtins__": {}}, {k: Fraction(v) for k, v in values.items()})
                require(exact == Fraction(expected), f"Wrong answer key: {group}")
                equation = re.sub(r"[a-d]", lambda m: str(values[m[0]]), formula)
                number = float(expected) if "." in expected else int(expected)
                answer = encode({"status": "answer", "value": number, "unit": unit,
                                 "explanation": f"{answer} {equation} = {expected}."})
                require(Fraction(str(json.loads(answer)["value"])) == exact, f"Wrong serialized value: {group}")
                checks += 1
            elif schema == "abstention":
                missing, next_step = answer
                answer = encode({"status": "insufficient_data", "missing": missing, "next_step": next_step})
            rows.append({
                "id": f"{group}-{language}", "group": group, "split": split, "language": language,
                "task": task, "output_schema": schema, "synthetic": True,
                "source": "Original hypothetical case authored for BoursaMind V2",
                "eligible": split == "train",
                "messages": [
                    {"role": "system", "content": INSTRUCTIONS[i] + FORMATS[schema][i]},
                    {"role": "user", "content": PREFIX[i] + prompt},
                    {"role": "assistant", "content": answer},
                ],
            })
    return rows, checks


def normalized(row):
    prompt = row["messages"][1]["content"].casefold()
    return " ".join(re.findall(r"[^\W\d_]+", prompt))


def validate(rows, legacy_test):
    seen = set()
    comparisons = [(row, normalized(row), False) for row in rows]
    comparisons.extend((row, normalized(row), True) for row in legacy_test)
    for row in rows:
        key = normalized(row)
        require(key not in seen, f"Duplicate prompt: {row['id']}")
        seen.add(key)
        messages = row["messages"]
        require(all(m["content"].strip() for m in messages), f"Empty message: {row['id']}")
        schema = row["output_schema"]
        if schema != "analysis":
            answer = json.loads(messages[-1]["content"])
            require(answer.keys() == SCHEMAS[schema].keys(), f"Schema mismatch: {row['id']}")
            require(answer["status"] == SCHEMAS[schema]["status"], f"Status mismatch: {row['id']}")
        else:
            require(not messages[-1]["content"].startswith("{"), f"Expected prose: {row['id']}")
        for other, other_key, frozen in comparisons:
            if (row["split"] == other["split"] and not frozen) or row["language"] != other["language"]:
                continue
            similarity = SequenceMatcher(None, key, other_key, autojunk=False).ratio()
            require(similarity < 0.8, f"Similar prompts across splits: {row['id']}")


def build_v2():
    legacy_path = TRAINING_DIR / "test.jsonl"
    legacy_bytes = legacy_path.read_bytes()
    legacy_test = [json.loads(line) for line in legacy_bytes.decode("utf-8").splitlines()]
    rows, checks = build_rows()
    validate(rows, legacy_test)
    payload = {
        f"{split}.jsonl": "".join(encode(r) + "\n" for r in rows if r["split"] == split).encode("utf-8")
        for split in SPLITS
    }
    archive = TRAINING_DIR / "BoursaMind_Financial_Training_V2.zip"
    if archive.exists():
        with zipfile.ZipFile(archive) as previous:
            require(previous.read("test.jsonl") == payload["test.jsonl"], "Frozen V2 test would change")
    manifest = {
        "version": 2, "total": len(rows),
        "by_split": dict(Counter(r["split"] for r in rows)),
        "by_language": dict(Counter(r["language"] for r in rows)),
        "by_task": dict(Counter(r["task"] for r in rows)),
        "source_counts": {"original_hypothetical": len(rows), "reused": 0},
        "output_schemas": SCHEMAS,
        "eligibility": "Only train records are eligible for fitting. Validation and test are held out.",
        "split_groups": {s: sorted({r["group"] for r in rows if r["split"] == s}) for s in SPLITS},
        "v1_test_sha256": digest(legacy_bytes),
        "files": {name: {"sha256": digest(data), "bytes": len(data)} for name, data in payload.items()},
        "validation": {"exact_arithmetic_checks": checks, "unique_normalized_prompts": len(rows),
                       "cross_split_similarity_threshold": 0.8, "v1_test_records_screened": len(legacy_test)},
    }
    payload["manifest.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for name, data in payload.items():
            output.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    archive.write_bytes(buffer.getvalue())
    with zipfile.ZipFile(archive) as output:
        require(output.testzip() is None and output.namelist() == list(payload), "Invalid ZIP")
        require(all(output.read(name) == data for name, data in payload.items()), "ZIP payload mismatch")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"{archive}\nSHA-256 {digest(archive.read_bytes())}")


NEXT_CASES = (
    ("cash-availability", "train", "financial_risk", "analysis",
     ("The treasury schedule lists restricted cash pledged to a lender. A manager calls it available for payroll. Evaluate that claim.",
      "Le relevé de trésorerie indique des fonds bloqués en garantie d'un prêt. Un responsable les juge disponibles pour la paie. Évaluez cette affirmation.",
      "يكشف جدول الخزينة عن نقد مقيّد مرهون لمقرض. يقول مدير إنه متاح لدفع الأجور. قيّم هذا الادعاء."),
     ("The schedule identifies pledged cash. Payroll availability is unverified. Check the pledge agreement and withdrawal restrictions before counting it as available cash.",
      "Le relevé identifie des fonds donnés en garantie. Leur disponibilité pour la paie reste à confirmer. Vérifier le contrat et les restrictions de retrait avant de les inclure dans la trésorerie disponible.",
      "يحدد الجدول نقدًا مرهونًا. لم يثبت توفره لدفع الأجور. افحص عقد الرهن وقيود السحب قبل إدراجه ضمن النقد المتاح.")),
    ("cash-bridge", "train", "accounting", "calculation",
     ("Opening cash was {a}, operating inflow {b}, investing outflow {c} and financing inflow {d}, all in TND thousands. No other movements occurred. Compute closing cash.",
      "La trésorerie initiale vaut {a}, les entrées d'exploitation {b}, les sorties d'investissement {c} et les entrées de financement {d}, en milliers de TND. Aucun autre mouvement. Calculez la trésorerie finale.",
      "بلغ النقد الافتتاحي {a} والتدفق التشغيلي الداخل {b} والاستثماري الخارج {c} والتمويلي الداخل {d}، بآلاف الدنانير التونسية. لا توجد حركات أخرى. احسب النقد الختامي."),
     ("Add inflows to opening cash and subtract the investing outflow.",
      "Ajouter les entrées à la trésorerie initiale et retrancher la sortie d'investissement.",
      "أضف التدفقات الداخلة إلى النقد الافتتاحي واطرح التدفق الاستثماري الخارج."),
     (82, 49, 71, 16), "a+b-c+d", "76", "TND_thousand"),
    ("no-credit-sales", "validation", "uncertainty", "abstention",
     ("Credit sales were zero and receivables include balances from earlier periods. Compute this period's collection days using current credit sales as the denominator, if defined.",
      "Les ventes à crédit sont nulles et les créances comprennent des soldes antérieurs. Calculez le délai de recouvrement avec les ventes à crédit courantes au dénominateur, si le ratio est défini.",
      "المبيعات الآجلة صفر وتشمل الذمم أرصدة سابقة. احسب أيام التحصيل باستخدام المبيعات الآجلة الحالية مقامًا، إذا كانت النسبة معرّفة."),
     (("A nonzero denominator. Current credit sales are zero.", "Report the ratio as undefined and inspect ageing of the outstanding balances."),
      ("Un dénominateur non nul. Les ventes à crédit courantes sont nulles.", "Indiquer que le ratio est indéfini et examiner l'ancienneté des soldes."),
      ("مقام غير صفري. المبيعات الآجلة الحالية صفر.", "اذكر أن النسبة غير معرّفة وافحص أعمار الأرصدة القائمة."))),
    ("insurance-exhibit", "test", "financial_reporting", "analysis",
     ("Write a credit memo. Exhibit E confirms a warehouse outage. Exhibit F shows an insurance claim filed with no insurer decision. Does the evidence establish recovery?",
      "Rédigez une note de crédit. La pièce E confirme l'arrêt d'un entrepôt. La pièce F indique une demande d'indemnisation sans décision de l'assureur. Le recouvrement est-il établi ?",
      "اكتب مذكرة ائتمانية. يؤكد المستند E توقف مستودع. يبين المستند F تقديم مطالبة تأمينية دون قرار من المؤمن. هل ثبت التحصيل؟"),
     ("Exhibit E confirms the outage and Exhibit F supports filing of the claim only. Recovery amount and timing remain unknown. Obtain the insurer's decision and assess liquidity without assuming proceeds.",
      "La pièce E confirme l'arrêt et la pièce F établit uniquement le dépôt de la demande. Montant et délai restent inconnus. Obtenir la décision de l'assureur et évaluer la liquidité sans supposer d'encaissement.",
      "يؤكد المستند E التوقف ويثبت المستند F تقديم المطالبة فقط. مبلغ التحصيل وتوقيته غير معلومين. اطلب قرار المؤمن وقيّم السيولة دون افتراض قبض التعويض.")),
)


def next_candidates():
    frozen = []
    for version in (1, 2):
        path = TRAINING_DIR / f"BoursaMind_Financial_Training_V{version}.zip"
        with zipfile.ZipFile(path) as archive:
            frozen.extend(json.loads(line) for line in archive.read("test.jsonl").splitlines())
    cases = tuple(case for case in CASES if case[1] == "train") + NEXT_CASES
    rows, checks = build_rows(cases)
    validate(rows, frozen)
    for row in rows:
        row["source"] = ("Original hypothetical case authored for BoursaMind V2"
                         if row["group"] in {case[0] for case in CASES}
                         else "Original hypothetical case authored for Mission 03")
        row["training_permission"] = "undocumented"
        row["human_approval"] = "undocumented"
        row["data_quality"] = "automated_checks_passed"
        row["eligible"] = False
    return rows, checks


TRAINING_USE = "Internal BoursaMind Qwen 3.5 2B LoRA fine-tuning and experiment evaluation"


def approval_scope(rows):
    return {
        "dataset": "BoursaMind Financial Training V3",
        "training_use": TRAINING_USE,
        "train_ids": sorted(row["id"] for row in rows if row["split"] == "train"),
        "candidate_sha256": digest(encode(rows).encode("utf-8")),
    }


def export_approved(rows, checks, decision):
    scope = approval_scope(rows)
    require(decision.get("scope") == scope, "Approval does not match the current candidate scope")
    require(decision.get("decision") == "approved" and decision.get("training_permission") is True,
            "Owner approval and training permission must both be explicit")
    for field in ("owner", "evidence"):
        require(isinstance(decision.get(field), str) and decision[field].strip(), f"Missing approval {field}")
    approved = [
        dict(row, eligible=True, human_approval="approved", training_permission="granted")
        if row["split"] == "train" else row for row in rows
    ]
    payload = {
        f"{split}.jsonl": "".join(encode(row) + "\n" for row in approved if row["split"] == split).encode("utf-8")
        for split in SPLITS
    }
    manifest = {
        "version": 3, "approval": decision, "output_schemas": SCHEMAS,
        "by_split": dict(Counter(row["split"] for row in approved)),
        "arithmetic_checks": checks,
        "files": {name: {"sha256": digest(data), "bytes": len(data)} for name, data in payload.items()},
    }
    payload["manifest.json"] = encode(manifest).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in payload.items():
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(buffer) as archive:
        require(archive.testzip() is None and archive.namelist() == list(payload), "Invalid V3 ZIP")
        require(all(archive.read(name) == data for name, data in payload.items()), "V3 payload mismatch")
    path = TRAINING_DIR / "BoursaMind_Financial_Training_V3.zip"
    data = buffer.getvalue()
    if path.exists():
        require(path.read_bytes() == data, "Existing V3 ZIP differs from this approved export")
    else:
        with path.open("xb") as output:
            output.write(data)
    print(f"{path}\nSHA-256 {digest(path.read_bytes())}")


def main():
    parser = argparse.ArgumentParser(description="Inspect V3 candidates or export with documented owner approval.")
    parser.add_argument("--approval", type=Path, help="Owner decision JSON with scope, decision, training_permission, owner and evidence")
    args = parser.parse_args()
    rows, checks = next_candidates()
    if args.approval is not None:
        export_approved(rows, checks, json.loads(args.approval.read_text(encoding="utf-8")))
        return
    print(json.dumps({
        "approval_scope": approval_scope(rows),
        "total": len(rows),
        "by_split": Counter(row["split"] for row in rows),
        "by_language": Counter(row["language"] for row in rows),
        "by_task": Counter(row["task"] for row in rows),
        "arithmetic_checks": checks,
        "training_eligible": 0,
        "training_blocked": sum(row["split"] == "train" for row in rows),
        "export_blockers": ["Undocumented training permission", "Undocumented human approval"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

