"""Issuer identification for Collector documents and user questions.

An issuer is recognised from explicit evidence only: its ticker or legal-name aliases in a
question, and the original file name, title or web domain of a document. A document that
merely mentions a bank (as a counterparty, a shareholder, a depositary...) is not attributed
to that bank: attribution relies on the document's identity, never on its body text.
"""

import re
from urllib.parse import urlsplit

# code: (sector, display name, aliases for questions, file-name / title patterns, domains)
ISSUERS = {
    "BIAT": ("bank", "Banque Internationale Arabe de Tunisie",
             [r"biat", r"banque internationale arabe de tunisie"], [r"biat"], ["biat.com.tn"]),
    "BNA": ("bank", "Banque Nationale Agricole",
            [r"bna", r"bna bank", r"banque nationale agricole"], [r"bna[_-]?bank", r"^bna-etats"], ["bna.tn"]),
    "STB": ("bank", "Société Tunisienne de Banque",
            [r"stb", r"soci[eé]t[eé] tunisienne de banque"], [r"(?<![a-z])stb(?![a-z])"], ["stb.com.tn"]),
    "AMEN": ("bank", "Amen Bank", [r"amen ?bank", r"amen"], [r"amen[_-]?bank"], ["amenbank.com.tn"]),
    "TJARI": ("bank", "Attijari Bank",
              [r"attijari ?bank", r"attijari", r"tjari"], [r"attijari[_-]?bank", r"^tjari-"], ["attijaribank.com.tn"]),
    "BT": ("bank", "Banque de Tunisie",
           [r"banque de tunisie(?! et des)", r"bt"], [r"^bt_", r"banque[_-]de[_-]tunisie"], ["bt.com.tn"]),
    "BH": ("bank", "BH Bank", [r"bh ?bank", r"banque de l'habitat", r"\bbh\b"],
           [r"bh[_-]?bank", r"^bh_ef"], ["bhbank.tn"]),
    "UIB": ("bank", "Union Internationale de Banques",
            [r"uib", r"union internationale de banques"], [r"(?<![a-z])uib(?![a-z])"], ["uib.com.tn"]),
    "UBCI": ("bank", "Union Bancaire pour le Commerce et l'Industrie",
             [r"ubci"], [r"ubci"], ["ubci.tn"]),
    "ATB": ("bank", "Arab Tunisian Bank", [r"atb", r"arab tunisian bank"], [r"(?<![a-z])atb(?![a-z])"], ["atb.tn"]),
    "BTE": ("bank", "Banque de Tunisie et des Emirats",
            [r"bte", r"banque de tunisie et des [eé]mirats"], [r"(?<![a-z])bte(?![a-z])"], ["bte.com.tn"]),
    "BTL": ("bank", "Banque Tuniso-Libyenne",
            [r"btl", r"banque tuniso[- ]libyenne"], [r"(?<![a-z])btl(?![a-z])"], ["btl.tn"]),
    "WIFAK": ("bank", "Wifak International Bank",
              [r"wifak( international)?( bank)?"], [r"wifak"], ["wifakbank.com"]),
    "SIAME": ("industrial", "SIAME", [r"siame"], [r"siame"], []),
    "SFBT": ("industrial", "SFBT", [r"sfbt"], [r"sfbt"], []),
}

# Insurance or asset-management subsidiaries carry the bank's name but are other issuers.
SUBSIDIARY = re.compile(r"assurance|sicav|leasing|placement|capital|invest|fcp|vie[_-]|lloyd|amen[_-]?(alliance|premiere|tresor)")


def issuers_in_question(question):
    """Issuer codes explicitly named in a question (aliases, case-insensitive)."""
    text = question.lower()
    found = []
    for code, (_, _, aliases, _, _) in ISSUERS.items():
        if any(re.search(rf"(?<![a-z0-9]){alias}(?![a-z0-9])", text) for alias in aliases):
            found.append(code)
    # "Banque de Tunisie et des Emirats" must not also count as "Banque de Tunisie".
    if "BTE" in found and "BT" in found and not re.search(r"(?<![a-z])bt(?![a-z])", text):
        found.remove("BT")
    return found


def document_issuer(meta):
    """Issuer of a Collector document from its file name, title and domain, or None."""
    url = urlsplit(meta.get("url") or "")
    name = url.path.rsplit("/", 1)[-1].lower().replace("%20", " ")
    title = (meta.get("title") or "").lower()
    host = (url.hostname or "").lower()
    if SUBSIDIARY.search(name) or SUBSIDIARY.search(title):
        return None
    for code, (_, _, _, patterns, domains) in ISSUERS.items():
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return code
    for code, (_, _, _, patterns, _) in ISSUERS.items():
        if any(re.search(pattern, name) or re.search(pattern, title) for pattern in patterns):
            return code
    return None


def sector(code):
    return ISSUERS[code][0] if code in ISSUERS else "unknown"


def display_name(code):
    return ISSUERS[code][1] if code in ISSUERS else code
