"""Issuer identification for Collector documents and user questions.

An issuer is recognised from explicit evidence only: its ticker or legal-name aliases in a
question, and the original file name, title or web domain of a document. A document that
merely mentions an issuer (as a counterparty, a shareholder, a depositary...) is not attributed
to it: attribution relies on the document's identity, never on its body text.

The registry lives in config/issuers.json. When several issuers match a file name the most
specific (longest) match wins, so "bh_assurances" is BH Assurance, not BH Bank. A financial
statement of an issuer absent from the registry is attributed to its file-name stem
(statement_stem), with no invented name.
"""

import json
import re
from pathlib import Path

from app.config import PROJECT_ROOT
from urllib.parse import unquote, urlsplit

REGISTRY = PROJECT_ROOT / "config" / "issuers.json"
ISSUERS = json.loads(REGISTRY.read_text(encoding="utf-8"))["issuers"]

# Words naming another entity built on an issuer's name (its insurer, fund, leasing arm...):
# such a document belongs to that issuer only when the registry entry itself names the word.
SUBSIDIARY = re.compile(r"assurance|sicav|leasing|placement|capital|invest|fcp|vie[_-]|lloyd"
                        r"|amen[_-]?(alliance|premiere|tresor)")
STATEMENT = re.compile(r"^(.+?)[_-]+(?:ef[dcis][_-]?\d{6}|etats?[_-]financiers)")


def issuers_in_question(question):
    """Issuer codes explicitly named in a question (aliases, case-insensitive)."""
    # Arabic clitics before the article: "للبنك" (li + al-), "بالبنك", "والبنك" name "البنك".
    text = re.sub(r"(?<![\w])(?:لل|[وب]ال|[وب]لل)(?=\w)", "ال", question.lower())
    found = []
    for code, spec in ISSUERS.items():
        if any(re.search(rf"(?<![\w]){alias}(?![\w])", text) for alias in spec["aliases"]):
            found.append(code)
    # "Banque de Tunisie et des Emirats" must not also count as "Banque de Tunisie".
    if "BTE" in found and "BT" in found and not re.search(r"(?<![a-z])bt(?![a-z])", text):
        found.remove("BT")
    # A named insurer or leasing company built on a bank's name ("BH Assurance") is not the bank.
    for code in list(found):
        if ISSUERS[code]["sector"] == "bank" and any(
                other != code and ISSUERS[other]["sector"] != "bank"
                and any(re.search(alias, ISSUERS[other]["name"].lower()) for alias in ISSUERS[code]["aliases"])
                for other in found):
            found.remove(code)
    return found


def _names(meta):
    url = urlsplit(meta.get("url") or "")
    name = unquote(url.path.rsplit("/", 1)[-1]).lower()
    return name, (meta.get("title") or "").lower(), (url.hostname or "").lower()


def document_issuer(meta):
    """Registered issuer of a Collector document from its file name, title and domain, or None."""
    name, title, host = _names(meta)
    for code, spec in ISSUERS.items():
        if any(host == domain or host.endswith("." + domain) for domain in spec["domains"]):
            return code
    best = None
    for text in (name, title):
        for code, spec in ISSUERS.items():
            for pattern in spec["files"]:
                match = re.search(pattern, text)
                if match and (best is None or match.end() - match.start() > best[1].end() - best[1].start()):
                    best = (code, match, text)
        if best:
            break
    if not best:
        return None
    code, match, text = best
    if any(not (match.start() <= other.start() and other.end() <= match.end())
           for other in SUBSIDIARY.finditer(text)):
        return None  # e.g. "biat_capital_risque": another entity carrying the bank's name
    return code


def statement_stem(meta):
    """Issuer code for a financial statement of an unregistered issuer: its file-name stem."""
    name, _, _ = _names(meta)
    match = STATEMENT.search(name)
    if not match:
        return None
    stem = re.sub(r"[-_]+hors[-_]cote$", "", match.group(1))
    stem = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    return stem.upper() or None


def sector(code):
    return ISSUERS[code]["sector"] if code in ISSUERS else "unknown"


def display_name(code):
    return ISSUERS[code]["name"] if code in ISSUERS else code
