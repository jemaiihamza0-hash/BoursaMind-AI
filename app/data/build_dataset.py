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
LANGUAGES = ("en", "fr", "ar")
SPLITS = ("train", "validation", "test")
PREFIX = ("Hypothetical case. ", "Cas fictif. ", "Ø­Ø§Ù„Ø© Ø§ÙØªØ±Ø§Ø¶ÙŠØ©. ")
INSTRUCTIONS = (
    "Use only the case evidence and answer in English. ",
    "Utilisez uniquement les Ã©lÃ©ments du cas et rÃ©pondez en franÃ§ais. ",
    "Ø§Ø³ØªØ®Ø¯Ù… Ø£Ø¯Ù„Ø© Ø§Ù„Ø­Ø§Ù„Ø© ÙÙ‚Ø· ÙˆØ£Ø¬Ø¨ Ø¨Ø§Ù„Ø¹Ø±Ø¨ÙŠØ©. ",
)
SCHEMAS = {
    "calculation": {"status": "answer", "value": "number", "unit": "string", "explanation": "localized string"},
    "abstention": {"status": "insufficient_data", "missing": "localized string", "next_step": "localized string"},
    "analysis": "Localized plain text grounded in the prompt",
}
FORMATS = {
    "calculation": (
        "Return JSON only with status='answer', numeric value, unit and explanation with the formula and evidence.",
        "Retournez uniquement un JSON avec status='answer', value numÃ©rique, unit et explanation indiquant la formule et les donnÃ©es.",
        "Ø£Ø¹Ø¯ JSON ÙÙ‚Ø· Ø¨Ø§Ù„Ù…ÙØ§ØªÙŠØ­ status Ø¨Ù‚ÙŠÙ…Ø© answer Ùˆvalue Ø±Ù‚Ù…ÙŠØ© Ùˆunit Ùˆexplanation ØªØªØ¶Ù…Ù† Ø§Ù„ØµÙŠØºØ© ÙˆØ§Ù„Ø£Ø¯Ù„Ø©.",
    ),
    "abstention": (
        "Return JSON only with status='insufficient_data', missing and next_step.",
        "Retournez uniquement un JSON avec status='insufficient_data', missing et next_step.",
        "Ø£Ø¹Ø¯ JSON ÙÙ‚Ø· Ø¨Ø§Ù„Ù…ÙØ§ØªÙŠØ­ status Ø¨Ù‚ÙŠÙ…Ø© insufficient_data Ùˆmissing Ùˆnext_step.",
    ),
    "analysis": (
        "Answer in plain text and distinguish evidence from inference.",
        "RÃ©pondez en texte simple et distinguez les faits des dÃ©ductions.",
        "Ø£Ø¬Ø¨ Ø¨Ù†Øµ Ø¹Ø§Ø¯ÙŠ ÙˆÙ…ÙŠÙ‘Ø² Ø¨ÙŠÙ† Ø§Ù„Ø£Ø¯Ù„Ø© ÙˆØ§Ù„Ø§Ø³ØªÙ†ØªØ§Ø¬Ø§Øª.",
    ),
}

# Each case is independently authored. Translations share one frozen split.
# Calculation keys are manually authored and checked against exact arithmetic.
CASES = (
    ("supplier-accrual", "train", "accounting", "analysis",
     ("A supplier delivered maintenance before closing. The invoice arrived after closing. How should the completed work be reflected?",
      "Un fournisseur a rÃ©alisÃ© la maintenance avant la clÃ´ture. La facture est arrivÃ©e aprÃ¨s. Comment comptabiliser la prestation rÃ©alisÃ©e ?",
      "Ø£Ù†Ø¬Ø² Ø§Ù„Ù…ÙˆØ±Ø¯ Ø§Ù„ØµÙŠØ§Ù†Ø© Ù‚Ø¨Ù„ Ø§Ù„Ø¥Ù‚ÙØ§Ù„ ÙˆÙˆØµÙ„Øª Ø§Ù„ÙØ§ØªÙˆØ±Ø© Ø¨Ø¹Ø¯Ù‡. ÙƒÙŠÙ ØªÙØ¹Ø§Ù„Ø¬ Ø§Ù„Ø®Ø¯Ù…Ø© Ø§Ù„Ù…Ù†Ø¬Ø²Ø©ØŸ"),
     ("Recognize a maintenance expense and an accrued liability at closing if the amount can be reliably estimated. Receipt of the invoice alone does not determine the expense period.",
      "Constater une charge de maintenance et une dette Ã  la clÃ´ture si le montant peut Ãªtre estimÃ© de faÃ§on fiable. La rÃ©ception de la facture ne dÃ©termine pas Ã  elle seule la pÃ©riode de la charge.",
      "ÙŠÙØ«Ø¨Øª Ù…ØµØ±ÙˆÙ ØµÙŠØ§Ù†Ø© ÙˆØ§Ù„ØªØ²Ø§Ù… Ù…Ø³ØªØ­Ù‚ Ø¹Ù†Ø¯ Ø§Ù„Ø¥Ù‚ÙØ§Ù„ Ø¥Ø°Ø§ Ø£Ù…ÙƒÙ† ØªÙ‚Ø¯ÙŠØ± Ø§Ù„Ù…Ø¨Ù„Øº Ø¨Ø´ÙƒÙ„ Ù…ÙˆØ«ÙˆÙ‚. Ù„Ø§ ÙŠØ­Ø¯Ø¯ ÙˆØµÙˆÙ„ Ø§Ù„ÙØ§ØªÙˆØ±Ø© ÙˆØ­Ø¯Ù‡ ÙØªØ±Ø© Ø§Ù„Ù…ØµØ±ÙˆÙ.")),
    ("internal-balances", "train", "statement_scope", "analysis",
     ("The parent shows a receivable from its controlled subsidiary. The subsidiary shows the matching payable. Explain their treatment in separate and group accounts.",
      "La mÃ¨re prÃ©sente une crÃ©ance sur sa filiale contrÃ´lÃ©e, qui prÃ©sente la dette correspondante. Expliquez le traitement dans les comptes individuels et du groupe.",
      "ØªÙØ¸Ù‡Ø± Ø§Ù„Ø´Ø±ÙƒØ© Ø§Ù„Ø£Ù… Ø°Ù…Ø© Ù…Ø¯ÙŠÙ†Ø© Ø¹Ù„Ù‰ ØªØ§Ø¨Ø¹ØªÙ‡Ø§ Ø§Ù„Ø®Ø§Ø¶Ø¹Ø© Ù„Ù„Ø³ÙŠØ·Ø±Ø©ØŒ ÙˆØªÙØ¸Ù‡Ø± Ø§Ù„ØªØ§Ø¨Ø¹Ø© Ø§Ù„Ø§Ù„ØªØ²Ø§Ù… Ø§Ù„Ù…Ù‚Ø§Ø¨Ù„. Ø§Ø´Ø±Ø­ Ø§Ù„Ù…Ø¹Ø§Ù„Ø¬Ø© ÙÙŠ Ø§Ù„Ù‚ÙˆØ§Ø¦Ù… Ø§Ù„Ù…Ù†ÙØµÙ„Ø© ÙˆÙ‚ÙˆØ§Ø¦Ù… Ø§Ù„Ù…Ø¬Ù…ÙˆØ¹Ø©."),
     ("The balances remain in each entity's separate accounts. Eliminate the matching intragroup receivable and payable on consolidation because the group has no claim against itself.",
      "Les soldes restent dans les comptes individuels. En consolidation, Ã©liminer la crÃ©ance et la dette intragroupe correspondantes : le groupe ne dÃ©tient pas de crÃ©ance sur lui-mÃªme.",
      "ØªØ¨Ù‚Ù‰ Ø§Ù„Ø£Ø±ØµØ¯Ø© ÙÙŠ Ø§Ù„Ù‚ÙˆØ§Ø¦Ù… Ø§Ù„Ù…Ù†ÙØµÙ„Ø© Ù„ÙƒÙ„ Ù…Ù†Ø´Ø£Ø©. Ø¹Ù†Ø¯ Ø§Ù„ØªÙˆØ­ÙŠØ¯ ØªÙØ³ØªØ¨Ø¹Ø¯ Ø§Ù„Ø°Ù…Ø© Ø§Ù„Ù…Ø¯ÙŠÙ†Ø© ÙˆØ§Ù„Ø¯Ø§Ø¦Ù†Ø© Ø§Ù„Ù…ØªÙ‚Ø§Ø¨Ù„ØªØ§Ù† Ù„Ø£Ù† Ø§Ù„Ù…Ø¬Ù…ÙˆØ¹Ø© Ù„Ø§ ØªÙ…Ù„Ùƒ Ø­Ù‚Ù‹Ø§ Ø¹Ù„Ù‰ Ù†ÙØ³Ù‡Ø§.")),
    ("quick-assets", "train", "ratios", "calculation",
     ("Cash, liquid short-term investments and net receivables are {a}, {b} and {c}. Current liabilities are {d}. Compute the quick ratio using only those liquid assets.",
      "La trÃ©sorerie, les placements liquides Ã  court terme et les crÃ©ances nettes valent {a}, {b} et {c}. Le passif courant vaut {d}. Calculez le ratio de liquiditÃ© rÃ©duite avec ces seuls actifs.",
      "ÙŠØ¨Ù„Øº Ø§Ù„Ù†Ù‚Ø¯ ÙˆØ§Ù„Ø§Ø³ØªØ«Ù…Ø§Ø±Ø§Øª Ø§Ù„Ù‚ØµÙŠØ±Ø© Ø§Ù„Ø³Ø§Ø¦Ù„Ø© ÙˆØµØ§ÙÙŠ Ø§Ù„Ø°Ù…Ù… Ø§Ù„Ù…Ø¯ÙŠÙ†Ø© {a} Ùˆ{b} Ùˆ{c}. Ø§Ù„Ø®ØµÙˆÙ… Ø§Ù„Ù…ØªØ¯Ø§ÙˆÙ„Ø© {d}. Ø§Ø­Ø³Ø¨ Ù†Ø³Ø¨Ø© Ø§Ù„Ø³ÙŠÙˆÙ„Ø© Ø§Ù„Ø³Ø±ÙŠØ¹Ø© Ø¨Ø§Ø³ØªØ®Ø¯Ø§Ù… Ù‡Ø°Ù‡ Ø§Ù„Ø£ØµÙˆÙ„ ÙÙ‚Ø·."),
     ("Add the three liquid asset balances and divide by current liabilities.", "Additionner les trois actifs liquides et diviser par le passif courant.", "Ø§Ø¬Ù…Ø¹ Ø£Ø±ØµØ¯Ø© Ø§Ù„Ø£ØµÙˆÙ„ Ø§Ù„Ø³Ø§Ø¦Ù„Ø© Ø§Ù„Ø«Ù„Ø§Ø«Ø© ÙˆØ§Ù‚Ø³Ù…Ù‡Ø§ Ø¹Ù„Ù‰ Ø§Ù„Ø®ØµÙˆÙ… Ø§Ù„Ù…ØªØ¯Ø§ÙˆÙ„Ø©."),
     (24, 12, 54, 120), "(a+b+c)/d", "0.75", "ratio"),
    ("bank-funding", "train", "banking", "analysis",
     ("A bank receives a customer's demand deposit. Explain whose asset it is and whose liability it is.",
      "Une banque reÃ§oit un dÃ©pÃ´t Ã  vue d'un client. Pour qui constitue-t-il un actif et pour qui un passif ?",
      "ÙŠØªÙ„Ù‚Ù‰ Ø¨Ù†Ùƒ ÙˆØ¯ÙŠØ¹Ø© ØªØ­Øª Ø§Ù„Ø·Ù„Ø¨ Ù…Ù† Ø¹Ù…ÙŠÙ„. Ù„Ù…Ù† ØªÙ…Ø«Ù„ Ø£ØµÙ„Ù‹Ø§ ÙˆÙ„Ù…Ù† ØªÙ…Ø«Ù„ Ø§Ù„ØªØ²Ø§Ù…Ù‹Ø§ØŸ"),
     ("The customer's claim on the bank is an asset for the customer and a repayment obligation for the bank.",
      "La crÃ©ance sur la banque constitue un actif pour le client et une obligation de remboursement pour la banque.",
      "Ø­Ù‚ Ø§Ù„Ø¹Ù…ÙŠÙ„ Ø¹Ù„Ù‰ Ø§Ù„Ø¨Ù†Ùƒ Ø£ØµÙ„ Ù„Ù„Ø¹Ù…ÙŠÙ„ ÙˆØ§Ù„ØªØ²Ø§Ù… Ø¨Ø§Ù„Ø³Ø¯Ø§Ø¯ Ø¹Ù„Ù‰ Ø§Ù„Ø¨Ù†Ùƒ.")),
    ("period-bridge", "train", "statement_comparison", "calculation",
     ("Operating cash flow was {a} last period and {b} this period, in TND thousands. Both statements cover the same scope and duration. Compute the absolute change.",
      "Le flux de trÃ©sorerie d'exploitation est passÃ© de {a} Ã  {b} milliers de TND, Ã  pÃ©rimÃ¨tre et durÃ©e identiques. Calculez la variation absolue.",
      "Ø¨Ù„Øº Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„Ù†Ù‚Ø¯ÙŠ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ {a} ÙÙŠ Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø³Ø§Ø¨Ù‚Ø© Ùˆ{b} ÙÙŠ Ø§Ù„Ø­Ø§Ù„ÙŠØ© Ø¨Ø¢Ù„Ø§Ù Ø§Ù„Ø¯Ù†Ø§Ù†ÙŠØ± Ø§Ù„ØªÙˆÙ†Ø³ÙŠØ©ØŒ Ù…Ø¹ ØªØ·Ø§Ø¨Ù‚ Ø§Ù„Ù†Ø·Ø§Ù‚ ÙˆØ§Ù„Ù…Ø¯Ø©. Ø§Ø­Ø³Ø¨ Ø§Ù„ØªØºÙŠØ± Ø§Ù„Ù…Ø·Ù„Ù‚."),
     ("Subtract the prior period from the current period.", "Soustraire le montant prÃ©cÃ©dent du montant courant.", "Ø§Ø·Ø±Ø­ Ù…Ø¨Ù„Øº Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø³Ø§Ø¨Ù‚Ø© Ù…Ù† Ù…Ø¨Ù„Øº Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ©."),
     (460, 315), "b-a", "-145", "TND_thousand"),
    ("cash-divergence", "train", "company_analysis", "analysis",
     ("Profit increased while operating cash flow declined and receivables rose. What is plausible and what would you inspect?",
      "Le rÃ©sultat augmente alors que le flux opÃ©rationnel baisse et que les crÃ©ances progressent. Quelle hypothÃ¨se examiner et avec quelles piÃ¨ces ?",
      "Ø§Ø±ØªÙØ¹ Ø§Ù„Ø±Ø¨Ø­ Ø¨ÙŠÙ†Ù…Ø§ Ø§Ù†Ø®ÙØ¶ Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ ÙˆØ²Ø§Ø¯Øª Ø§Ù„Ø°Ù…Ù… Ø§Ù„Ù…Ø¯ÙŠÙ†Ø©. Ù…Ø§ Ø§Ù„ØªÙØ³ÙŠØ± Ø§Ù„Ù…Ø­ØªÙ…Ù„ ÙˆÙ…Ø§ Ø§Ù„Ø°ÙŠ ØªÙØ­ØµÙ‡ØŸ"),
     ("Slower collections could contribute to the divergence. Check ageing, subsequent receipts and the operating cash-flow reconciliation before attributing the whole decline to receivables.",
      "Un ralentissement des encaissements pourrait contribuer Ã  l'Ã©cart. Examiner l'anciennetÃ©, les encaissements ultÃ©rieurs et le rapprochement des flux avant d'attribuer toute la baisse aux crÃ©ances.",
      "Ù‚Ø¯ ÙŠØ³Ù‡Ù… Ø¨Ø·Ø¡ Ø§Ù„ØªØ­ØµÙŠÙ„ ÙÙŠ Ø§Ù„ØªØ¨Ø§ÙŠÙ†. Ø§ÙØ­Øµ Ø£Ø¹Ù…Ø§Ø± Ø§Ù„Ø°Ù…Ù… ÙˆØ§Ù„ØªØ­ØµÙŠÙ„ Ø§Ù„Ù„Ø§Ø­Ù‚ ÙˆØªØ³ÙˆÙŠØ© Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ Ù‚Ø¨Ù„ Ù†Ø³Ø¨Ø© ÙƒØ§Ù…Ù„ Ø§Ù„Ø§Ù†Ø®ÙØ§Ø¶ Ø¥Ù„Ù‰ Ø§Ù„Ø°Ù…Ù….")),
    ("repair-network", "train", "swot", "analysis",
     ("A distributor has its own repair network. Its internal records show recurring technician vacancies. A competing repair provider has announced local expansion. Classify the evidence in a SWOT.",
      "Un distributeur dispose de son propre rÃ©seau de rÃ©paration. Ses relevÃ©s signalent des postes de techniciens rÃ©guliÃ¨rement vacants. Un rÃ©parateur concurrent annonce une expansion locale. Classez ces Ã©lÃ©ments dans une SWOT.",
      "ÙŠÙ…Ù„Ùƒ Ù…ÙˆØ²Ø¹ Ø´Ø¨ÙƒØ© ØµÙŠØ§Ù†Ø© Ø®Ø§ØµØ©ØŒ ÙˆØªØ¸Ù‡Ø± Ø³Ø¬Ù„Ø§ØªÙ‡ Ø´ÙˆØ§ØºØ± Ù…ØªÙƒØ±Ø±Ø© Ù„Ù„ÙÙ†ÙŠÙŠÙ†. Ø£Ø¹Ù„Ù† Ù…Ù†Ø§ÙØ³ ÙÙŠ Ø§Ù„ØµÙŠØ§Ù†Ø© ØªÙˆØ³Ø¹Ù‹Ø§ Ù…Ø­Ù„ÙŠÙ‹Ø§. ØµÙ†Ù‘Ù Ø§Ù„Ø£Ø¯Ù„Ø© Ø¶Ù…Ù† SWOT."),
     ("Strength: owned repair network. Weakness: persistent vacancies. Threat: announced competitive expansion, with uncertain effects. There is no supported external opportunity in the case.",
      "Force : rÃ©seau propre. Faiblesse : postes durablement vacants. Menace : expansion concurrente annoncÃ©e, aux effets incertains. Aucune opportunitÃ© externe n'est Ã©tayÃ©e.",
      "Ø§Ù„Ù‚ÙˆØ©: Ø´Ø¨ÙƒØ© ØµÙŠØ§Ù†Ø© Ù…Ù…Ù„ÙˆÙƒØ©. Ø§Ù„Ø¶Ø¹Ù: Ø´ÙˆØ§ØºØ± Ù…Ø³ØªÙ…Ø±Ø©. Ø§Ù„ØªÙ‡Ø¯ÙŠØ¯: Ø§Ù„ØªÙˆØ³Ø¹ Ø§Ù„ØªÙ†Ø§ÙØ³ÙŠ Ø§Ù„Ù…Ø¹Ù„Ù† Ù…Ø¹ Ø£Ø«Ø± ØºÙŠØ± Ù…Ø¤ÙƒØ¯. Ù„Ø§ ØªÙˆØ¬Ø¯ ÙØ±ØµØ© Ø®Ø§Ø±Ø¬ÙŠØ© Ù…Ø¯Ø¹ÙˆÙ…Ø© ÙÙŠ Ø§Ù„Ø­Ø§Ù„Ø©.")),
    ("port-proposal", "train", "pestel", "analysis",
     ("A hypothetical port authority is consulting on shore-power rules for ships. The proposal is unpublished in final form. Identify PESTEL factors and implications for a terminal operator.",
      "Une autoritÃ© portuaire fictive consulte sur l'alimentation Ã©lectrique Ã  quai. Le texte dÃ©finitif n'est pas publiÃ©. Identifiez les facteurs PESTEL et leurs implications pour un terminal.",
      "ØªØªØ´Ø§ÙˆØ± Ø³Ù„Ø·Ø© Ù…ÙŠÙ†Ø§Ø¡ Ø§ÙØªØ±Ø§Ø¶ÙŠØ© Ø¨Ø´Ø£Ù† ØªØ²ÙˆÙŠØ¯ Ø§Ù„Ø³ÙÙ† Ø¨Ø§Ù„ÙƒÙ‡Ø±Ø¨Ø§Ø¡ Ø¹Ù†Ø¯ Ø§Ù„Ø±ØµÙŠÙ. Ù„Ù… ÙŠÙÙ†Ø´Ø± Ø§Ù„Ù†Øµ Ø§Ù„Ù†Ù‡Ø§Ø¦ÙŠ. Ø­Ø¯Ù‘Ø¯ Ø¹ÙˆØ§Ù…Ù„ PESTEL ÙˆØ¢Ø«Ø§Ø±Ù‡Ø§ Ø¹Ù„Ù‰ Ù…Ø´ØºÙ‘Ù„ Ø§Ù„Ù…Ø­Ø·Ø©."),
     ("Legal: possible future obligations, contingent on the final rule. Environmental: potential reduction in local emissions. Technological: compatibility and grid capacity need review. The case does not establish costs or implementation dates.",
      "Juridique : obligations Ã©ventuelles selon le texte final. Environnemental : baisse possible des Ã©missions locales. Technologique : compatibilitÃ© et capacitÃ© du rÃ©seau Ã  examiner. Les coÃ»ts et dÃ©lais restent inconnus.",
      "Ù‚Ø§Ù†ÙˆÙ†ÙŠ: Ø§Ù„ØªØ²Ø§Ù…Ø§Øª Ù…Ø­ØªÙ…Ù„Ø© ØªØªÙˆÙ‚Ù Ø¹Ù„Ù‰ Ø§Ù„Ù†Øµ Ø§Ù„Ù†Ù‡Ø§Ø¦ÙŠ. Ø¨ÙŠØ¦ÙŠ: Ø§Ø­ØªÙ…Ø§Ù„ Ø®ÙØ¶ Ø§Ù„Ø§Ù†Ø¨Ø¹Ø§Ø«Ø§Øª Ø§Ù„Ù…Ø­Ù„ÙŠØ©. ØªÙ‚Ù†ÙŠ: ÙŠÙ„Ø²Ù… ÙØ­Øµ Ø§Ù„ØªÙˆØ§ÙÙ‚ ÙˆØ³Ø¹Ø© Ø§Ù„Ø´Ø¨ÙƒØ©. Ø§Ù„ØªÙƒØ§Ù„ÙŠÙ ÙˆØ§Ù„Ù…ÙˆØ§Ø¹ÙŠØ¯ ØºÙŠØ± Ù…Ø¹Ù„ÙˆÙ…Ø©.")),
    ("customer-default", "train", "financial_risk", "analysis",
     ("A major customer disputes invoices and has missed a scheduled payment. Identify the risk and propose evidence-based controls.",
      "Un client important conteste des factures et a manquÃ© une Ã©chÃ©ance. Identifiez le risque et proposez des contrÃ´les fondÃ©s sur les Ã©lÃ©ments disponibles.",
      "ÙŠØ¹ØªØ±Ø¶ Ø¹Ù…ÙŠÙ„ Ø±Ø¦ÙŠØ³ÙŠ Ø¹Ù„Ù‰ ÙÙˆØ§ØªÙŠØ± ÙˆØªØ®Ù„Ù‘Ù Ø¹Ù† Ø¯ÙØ¹Ø© Ù…Ø¬Ø¯ÙˆÙ„Ø©. Ø­Ø¯Ù‘Ø¯ Ø§Ù„Ø®Ø·Ø± ÙˆØ§Ù‚ØªØ±Ø­ Ø¶ÙˆØ§Ø¨Ø· ØªØ³ØªÙ†Ø¯ Ø¥Ù„Ù‰ Ø§Ù„Ø£Ø¯Ù„Ø©."),
     ("Credit and concentration risk have increased. Confirm disputed amounts, obtain a repayment plan and review exposure limits. The facts do not establish the final loss.",
      "Les risques de crÃ©dit et de concentration augmentent. Confirmer les montants contestÃ©s, obtenir un plan de paiement et revoir les limites d'exposition. La perte finale n'est pas Ã©tablie.",
      "Ø§Ø±ØªÙØ¹Øª Ù…Ø®Ø§Ø·Ø± Ø§Ù„Ø§Ø¦ØªÙ…Ø§Ù† ÙˆØ§Ù„ØªØ±ÙƒÙŠØ². ØªØ­Ù‚Ù‘Ù‚ Ù…Ù† Ø§Ù„Ù…Ø¨Ø§Ù„Øº Ø§Ù„Ù…ØªÙ†Ø§Ø²Ø¹ Ø¹Ù„ÙŠÙ‡Ø§ ÙˆØ§Ø·Ù„Ø¨ Ø®Ø·Ø© Ø³Ø¯Ø§Ø¯ ÙˆØ±Ø§Ø¬Ø¹ Ø­Ø¯ÙˆØ¯ Ø§Ù„ØªØ¹Ø±Ø¶. Ù„Ù… ØªØªØ­Ø¯Ø¯ Ø§Ù„Ø®Ø³Ø§Ø±Ø© Ø§Ù„Ù†Ù‡Ø§Ø¦ÙŠØ©.")),
    ("discounted-project", "train", "investment", "calculation",
     ("A project costs {a} now and pays {b} at year-end with no terminal value. The annual discount rate is {c}%. Compute NPV in TND.",
      "Un projet coÃ»te {a} aujourd'hui et rapporte {b} en fin d'annÃ©e, sans valeur terminale. Le taux d'actualisation annuel est de {c} %. Calculez la VAN en TND.",
      "ÙŠÙƒÙ„Ù Ø§Ù„Ù…Ø´Ø±ÙˆØ¹ {a} Ø§Ù„Ø¢Ù† ÙˆÙŠØ¯ÙØ¹ {b} ÙÙŠ Ù†Ù‡Ø§ÙŠØ© Ø§Ù„Ø³Ù†Ø© Ø¨Ù„Ø§ Ù‚ÙŠÙ…Ø© Ù†Ù‡Ø§Ø¦ÙŠØ©. Ù…Ø¹Ø¯Ù„ Ø§Ù„Ø®ØµÙ… Ø§Ù„Ø³Ù†ÙˆÙŠ {c}Ùª. Ø§Ø­Ø³Ø¨ ØµØ§ÙÙŠ Ø§Ù„Ù‚ÙŠÙ…Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ© Ø¨Ø§Ù„Ø¯ÙŠÙ†Ø§Ø± Ø§Ù„ØªÙˆÙ†Ø³ÙŠ."),
     ("Discount the year-end cash flow and subtract the initial cost.", "Actualiser le flux de fin d'annÃ©e et dÃ©duire le coÃ»t initial.", "Ø§Ø®ØµÙ… Ø§Ù„ØªØ¯ÙÙ‚ ÙÙŠ Ù†Ù‡Ø§ÙŠØ© Ø§Ù„Ø³Ù†Ø© Ø«Ù… Ø§Ø·Ø±Ø­ Ø§Ù„ØªÙƒÙ„ÙØ© Ø§Ù„Ø§Ø¨ØªØ¯Ø§Ø¦ÙŠØ©."),
     (1000, 1155, 10), "b/(1+c/100)-a", "50", "TND"),
    ("evidence-memo", "train", "financial_reporting", "analysis",
     ("Write a brief board note. Exhibit A states that operating cash flow declined. Exhibit B states that inventory increased. Neither exhibit explains the cause.",
      "RÃ©digez une courte note au conseil. La piÃ¨ce A indique une baisse du flux opÃ©rationnel. La piÃ¨ce B signale une hausse des stocks. Aucune ne prÃ©cise la cause.",
      "Ø§ÙƒØªØ¨ Ù…Ø°ÙƒØ±Ø© Ù…ÙˆØ¬Ø²Ø© Ù„Ù„Ù…Ø¬Ù„Ø³. ÙŠØ°ÙƒØ± Ø§Ù„Ù…Ø³ØªÙ†Ø¯ A ØªØ±Ø§Ø¬Ø¹ Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ ÙˆÙŠØ°ÙƒØ± Ø§Ù„Ù…Ø³ØªÙ†Ø¯ B Ø§Ø±ØªÙØ§Ø¹ Ø§Ù„Ù…Ø®Ø²ÙˆÙ†. Ù„Ø§ ÙŠÙˆØ¶Ø­ Ø£ÙŠ Ù…Ù†Ù‡Ù…Ø§ Ø§Ù„Ø³Ø¨Ø¨."),
     ("Finding: operating cash flow fell (Exhibit A) while inventory rose (Exhibit B). Inventory absorption is a hypothesis. Request the cash-flow reconciliation and an inventory ageing breakdown.",
      "Constat : le flux opÃ©rationnel recule (piÃ¨ce A) et les stocks augmentent (piÃ¨ce B). L'absorption de trÃ©sorerie par les stocks reste une hypothÃ¨se. Demander le rapprochement des flux et l'anciennetÃ© des stocks.",
      "Ø§Ù„Ù†ØªÙŠØ¬Ø©: Ø§Ù†Ø®ÙØ¶ Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ (Ø§Ù„Ù…Ø³ØªÙ†Ø¯ A) ÙˆØ²Ø§Ø¯ Ø§Ù„Ù…Ø®Ø²ÙˆÙ† (Ø§Ù„Ù…Ø³ØªÙ†Ø¯ B). Ø§Ø³ØªÙ‡Ù„Ø§Ùƒ Ø§Ù„Ù…Ø®Ø²ÙˆÙ† Ù„Ù„Ù†Ù‚Ø¯ ÙØ±Ø¶ÙŠØ©. Ø§Ø·Ù„Ø¨ ØªØ³ÙˆÙŠØ© Ø§Ù„ØªØ¯ÙÙ‚Ø§Øª ÙˆØªØ­Ù„ÙŠÙ„ Ø£Ø¹Ù…Ø§Ø± Ø§Ù„Ù…Ø®Ø²ÙˆÙ†.")),
    ("undefined-yield", "train", "uncertainty", "abstention",
     ("A bond term sheet gives its coupon and maturity but omits its purchase price. Can you calculate the buyer's yield to maturity?",
      "Une fiche obligataire donne le coupon et l'Ã©chÃ©ance mais omet le prix d'achat. Pouvez-vous calculer le rendement actuariel de l'acheteur ?",
      "ØªØ¹Ø±Ø¶ Ù†Ø´Ø±Ø© Ø³Ù†Ø¯ Ø§Ù„Ù‚Ø³ÙŠÙ…Ø© ÙˆØ§Ù„Ø§Ø³ØªØ­Ù‚Ø§Ù‚ Ù„ÙƒÙ†Ù‡Ø§ Ù„Ø§ ØªØ°ÙƒØ± Ø³Ø¹Ø± Ø§Ù„Ø´Ø±Ø§Ø¡. Ù‡Ù„ ÙŠÙ…ÙƒÙ† Ø­Ø³Ø§Ø¨ Ø¹Ø§Ø¦Ø¯ Ø§Ù„Ù…Ø´ØªØ±ÙŠ Ø­ØªÙ‰ Ø§Ù„Ø§Ø³ØªØ­Ù‚Ø§Ù‚ØŸ"),
     (("Purchase price and settlement terms.", "Obtain the settlement price and dated cash-flow schedule."),
      ("Prix d'achat et modalitÃ©s de rÃ¨glement.", "Obtenir le prix de rÃ¨glement et l'Ã©chÃ©ancier datÃ© des flux."),
      ("Ø³Ø¹Ø± Ø§Ù„Ø´Ø±Ø§Ø¡ ÙˆØ´Ø±ÙˆØ· Ø§Ù„ØªØ³ÙˆÙŠØ©.", "Ø§Ø·Ù„Ø¨ Ø³Ø¹Ø± Ø§Ù„ØªØ³ÙˆÙŠØ© ÙˆØ§Ù„Ø¬Ø¯ÙˆÙ„ Ø§Ù„Ù…Ø¤Ø±Ø® Ù„Ù„ØªØ¯ÙÙ‚Ø§Øª."))),
    ("asset-sale", "validation", "accounting", "calculation",
     ("Equipment with carrying amount {a} is sold for net proceeds {b}. Compute the disposal gain or loss in TND.",
      "Un Ã©quipement de valeur comptable {a} est cÃ©dÃ© pour un produit net de {b}. Calculez le rÃ©sultat de cession en TND.",
      "Ø¨ÙŠØ¹ Ù…Ø¹Ø¯Ù‘ Ø°Ùˆ Ù‚ÙŠÙ…Ø© Ø¯ÙØªØ±ÙŠØ© {a} Ø¨ØµØ§ÙÙŠ Ù…ØªØ­ØµÙ„Ø§Øª {b}. Ø§Ø­Ø³Ø¨ Ø±Ø¨Ø­ Ø£Ùˆ Ø®Ø³Ø§Ø±Ø© Ø§Ù„Ø§Ø³ØªØ¨Ø¹Ø§Ø¯ Ø¨Ø§Ù„Ø¯ÙŠÙ†Ø§Ø± Ø§Ù„ØªÙˆÙ†Ø³ÙŠ."),
     ("Net proceeds less carrying amount give a loss.", "Le produit net moins la valeur comptable donne une perte.", "Ø·Ø±Ø­ Ø§Ù„Ù‚ÙŠÙ…Ø© Ø§Ù„Ø¯ÙØªØ±ÙŠØ© Ù…Ù† ØµØ§ÙÙŠ Ø§Ù„Ù…ØªØ­ØµÙ„Ø§Øª ÙŠØ¹Ø·ÙŠ Ø®Ø³Ø§Ø±Ø©."),
     (780, 640), "b-a", "-140", "TND"),
    ("adjusted-comparative", "validation", "statement_comparison", "analysis",
     ("A company restated prior-year expenses. Its current report provides both originally published and restated prior figures. Which comparison is appropriate?",
      "Une sociÃ©tÃ© a retraitÃ© les charges de l'exercice prÃ©cÃ©dent. Le rapport courant prÃ©sente les chiffres antÃ©rieurs publiÃ©s et retraitÃ©s. Quelle comparaison utiliser ?",
      "Ø£Ø¹Ø§Ø¯Øª Ø´Ø±ÙƒØ© Ø¹Ø±Ø¶ Ù…ØµØ±ÙˆÙØ§Øª Ø§Ù„Ø³Ù†Ø© Ø§Ù„Ø³Ø§Ø¨Ù‚Ø©. ÙŠØ¹Ø±Ø¶ Ø§Ù„ØªÙ‚Ø±ÙŠØ± Ø§Ù„Ø­Ø§Ù„ÙŠ Ø§Ù„Ø£Ø±Ù‚Ø§Ù… Ø§Ù„Ø³Ø§Ø¨Ù‚Ø© Ø§Ù„Ø£ØµÙ„ÙŠØ© ÙˆØ§Ù„Ù…Ø¹Ø§Ø¯ Ø¹Ø±Ø¶Ù‡Ø§. Ù…Ø§ Ø§Ù„Ù…Ù‚Ø§Ø±Ù†Ø© Ø§Ù„Ù…Ù†Ø§Ø³Ø¨Ø©ØŸ"),
     ("Use the restated comparative if it aligns the accounting basis. Label it and explain the restatement and any remaining differences in scope or treatment.",
      "Utiliser le comparatif retraitÃ© s'il aligne les bases comptables. Le signaler et expliquer le retraitement ainsi que les Ã©carts rÃ©siduels de pÃ©rimÃ¨tre ou de traitement.",
      "Ø§Ø³ØªØ®Ø¯Ù… Ø§Ù„Ù…Ù‚Ø§Ø±Ù† Ø§Ù„Ù…Ø¹Ø§Ø¯ Ø¹Ø±Ø¶Ù‡ Ø¥Ø°Ø§ ÙˆØ­Ù‘Ø¯ Ø§Ù„Ø£Ø³Ø§Ø³ Ø§Ù„Ù…Ø­Ø§Ø³Ø¨ÙŠ. Ø¨ÙŠÙ‘Ù† Ø°Ù„Ùƒ ÙˆØ§Ø´Ø±Ø­ Ø¥Ø¹Ø§Ø¯Ø© Ø§Ù„Ø¹Ø±Ø¶ ÙˆØ£ÙŠ ÙØ±ÙˆÙ‚ Ù…ØªØ¨Ù‚ÙŠØ© ÙÙŠ Ø§Ù„Ù†Ø·Ø§Ù‚ Ø£Ùˆ Ø§Ù„Ù…Ø¹Ø§Ù„Ø¬Ø©.")),
    ("operating-leverage", "validation", "financial_risk", "calculation",
     ("Sales are {a} units. Contribution per unit is {b} TND and fixed costs are {c} TND. Estimate operating profit if volume drops by {d}%, holding the other inputs constant.",
      "Les ventes sont de {a} unitÃ©s. La marge sur coÃ»t variable unitaire est de {b} TND et les coÃ»ts fixes de {c} TND. Calculez le rÃ©sultat d'exploitation si le volume baisse de {d} %, toutes choses Ã©gales par ailleurs.",
      "Ø§Ù„Ù…Ø¨ÙŠØ¹Ø§Øª {a} ÙˆØ­Ø¯Ø© ÙˆÙ‡Ø§Ù…Ø´ Ø§Ù„Ù…Ø³Ø§Ù‡Ù…Ø© Ù„Ù„ÙˆØ­Ø¯Ø© {b} Ø¯Ù†Ø§Ù†ÙŠØ± ÙˆØ§Ù„ØªÙƒØ§Ù„ÙŠÙ Ø§Ù„Ø«Ø§Ø¨ØªØ© {c} Ø¯ÙŠÙ†Ø§Ø±. Ø§Ø­Ø³Ø¨ Ø§Ù„Ø±Ø¨Ø­ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ Ø¥Ø°Ø§ Ø§Ù†Ø®ÙØ¶ Ø§Ù„Ø­Ø¬Ù… {d}Ùª Ù…Ø¹ Ø«Ø¨Ø§Øª Ø§Ù„Ù…Ø¯Ø®Ù„Ø§Øª Ø§Ù„Ø£Ø®Ø±Ù‰."),
     ("Apply the volume shock before deducting fixed costs.", "Appliquer la baisse de volume avant de dÃ©duire les coÃ»ts fixes.", "Ø·Ø¨Ù‘Ù‚ Ø§Ù†Ø®ÙØ§Ø¶ Ø§Ù„Ø­Ø¬Ù… Ù‚Ø¨Ù„ Ø®ØµÙ… Ø§Ù„ØªÙƒØ§Ù„ÙŠÙ Ø§Ù„Ø«Ø§Ø¨ØªØ©."),
     (2400, 7, 11500, 25), "a*(1-d/100)*b-c", "1100", "TND"),
    ("covenant-definition", "validation", "uncertainty", "abstention",
     ("A lender's summary mentions an EBITDA covenant but gives neither its contractual definition nor its threshold. Can you conclude compliance?",
      "Un rÃ©sumÃ© bancaire mentionne un covenant d'EBITDA sans dÃ©finition contractuelle ni seuil. Peut-on conclure au respect de cette clause ?",
      "ÙŠØ°ÙƒØ± Ù…Ù„Ø®Øµ Ø§Ù„Ù…Ù‚Ø±Ø¶ ØªØ¹Ù‡Ø¯Ù‹Ø§ Ù…ØªØ¹Ù„Ù‚Ù‹Ø§ Ø¨Ù€ EBITDA Ø¯ÙˆÙ† ØªØ¹Ø±ÙŠÙÙ‡ Ø§Ù„ØªØ¹Ø§Ù‚Ø¯ÙŠ Ø£Ùˆ Ø­Ø¯Ù‡. Ù‡Ù„ ÙŠÙ…ÙƒÙ† Ø§Ù„Ø¬Ø²Ù… Ø¨Ø§Ù„Ø§Ù…ØªØ«Ø§Ù„ØŸ"),
     (("Contractual measure, threshold and applicable inputs.", "Request the signed terms and reconcile the applicable inputs."),
      ("Mesure contractuelle, seuil et donnÃ©es applicables.", "Demander la convention signÃ©e et rapprocher les donnÃ©es applicables."),
      ("Ø§Ù„Ù…Ù‚ÙŠØ§Ø³ Ø§Ù„ØªØ¹Ø§Ù‚Ø¯ÙŠ ÙˆØ§Ù„Ø­Ø¯ ÙˆØ§Ù„Ù…Ø¯Ø®Ù„Ø§Øª Ø§Ù„Ù…Ø¹ØªÙ…Ø¯Ø©.", "Ø§Ø·Ù„Ø¨ Ø§Ù„Ø¹Ù‚Ø¯ Ø§Ù„Ù…ÙˆÙ‚Ù‘Ø¹ ÙˆØ·Ø§Ø¨Ù‚ Ø§Ù„Ù…Ø¯Ø®Ù„Ø§Øª Ø§Ù„Ù…Ø¹ØªÙ…Ø¯Ø©."))),
    ("cash-interest-income", "test", "banking", "calculation",
     ("A bank reports interest income of {a} and interest expense of {b}, both in TND thousands. Determine net interest income before provisions and fees.",
      "Une banque prÃ©sente des produits d'intÃ©rÃªts de {a} et des charges d'intÃ©rÃªts de {b}, en milliers de TND. DÃ©terminez le revenu net d'intÃ©rÃªts avant provisions et commissions.",
      "Ø£Ø¨Ù„Øº Ø¨Ù†Ùƒ Ø¹Ù† Ø¥ÙŠØ±Ø§Ø¯Ø§Øª ÙÙˆØ§Ø¦Ø¯ {a} ÙˆÙ…ØµØ±ÙˆÙØ§Øª ÙÙˆØ§Ø¦Ø¯ {b} Ø¨Ø¢Ù„Ø§Ù Ø§Ù„Ø¯Ù†Ø§Ù†ÙŠØ± Ø§Ù„ØªÙˆÙ†Ø³ÙŠØ©. Ø§Ø­Ø³Ø¨ ØµØ§ÙÙŠ Ø¥ÙŠØ±Ø§Ø¯Ø§Øª Ø§Ù„ÙÙˆØ§Ø¦Ø¯ Ù‚Ø¨Ù„ Ø§Ù„Ù…Ø®ØµØµØ§Øª ÙˆØ§Ù„Ø¹Ù…ÙˆÙ„Ø§Øª."),
     ("Deduct interest expense from interest income.", "DÃ©duire les charges d'intÃ©rÃªts des produits d'intÃ©rÃªts.", "Ø§Ø·Ø±Ø­ Ù…ØµØ±ÙˆÙØ§Øª Ø§Ù„ÙÙˆØ§Ø¦Ø¯ Ù…Ù† Ø¥ÙŠØ±Ø§Ø¯Ø§Øª Ø§Ù„ÙÙˆØ§Ø¦Ø¯."),
     (890, 375), "a-b", "515", "TND_thousand"),
    ("acquisition-timing", "test", "statement_scope", "analysis",
     ("A group obtained control of a business partway through the current period. Why might the reported revenue comparison overstate underlying growth?",
      "Un groupe a obtenu le contrÃ´le d'une entreprise en cours d'exercice. Pourquoi la comparaison des chiffres d'affaires publiÃ©s peut-elle surestimer la croissance sous-jacente ?",
      "Ø­ØµÙ„Øª Ù…Ø¬Ù…ÙˆØ¹Ø© Ø¹Ù„Ù‰ Ø§Ù„Ø³ÙŠØ·Ø±Ø© Ø¹Ù„Ù‰ Ù…Ù†Ø´Ø£Ø© Ø®Ù„Ø§Ù„ Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ©. Ù„Ù…Ø§Ø°Ø§ Ù‚Ø¯ ØªØ¨Ø§Ù„Øº Ù…Ù‚Ø§Ø±Ù†Ø© Ø§Ù„Ø¥ÙŠØ±Ø§Ø¯Ø§Øª Ø§Ù„Ù…Ø¹Ù„Ù†Ø© ÙÙŠ ØªÙ‚Ø¯ÙŠØ± Ø§Ù„Ù†Ù…Ùˆ Ø§Ù„Ø£Ø³Ø§Ø³ÙŠØŸ"),
     ("The current consolidated period can include acquired revenue after control began, while the prior period excludes that business. Request a like-for-like bridge to isolate the scope effect.",
      "L'exercice courant peut inclure le chiffre d'affaires acquis aprÃ¨s la prise de contrÃ´le, absent du comparatif. Demander un rapprochement Ã  pÃ©rimÃ¨tre comparable pour isoler cet effet.",
      "Ù‚Ø¯ ØªØ´Ù…Ù„ Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ© Ø§Ù„Ù…ÙˆØ­Ø¯Ø© Ø¥ÙŠØ±Ø§Ø¯Ø§Øª Ø§Ù„Ù…Ù†Ø´Ø£Ø© Ù…Ù†Ø° Ø¨Ø¯Ø¡ Ø§Ù„Ø³ÙŠØ·Ø±Ø©ØŒ Ø¨ÙŠÙ†Ù…Ø§ ØªØ³ØªØ¨Ø¹Ø¯Ù‡Ø§ Ø§Ù„ÙØªØ±Ø© Ø§Ù„Ø³Ø§Ø¨Ù‚Ø©. Ø§Ø·Ù„Ø¨ ØªØ³ÙˆÙŠØ© Ø¹Ù„Ù‰ Ù†Ø·Ø§Ù‚ Ù…ØªÙ…Ø§Ø«Ù„ Ù„Ø¹Ø²Ù„ Ø£Ø«Ø± Ø§Ù„ØªØºÙŠØ± ÙÙŠ Ø§Ù„Ù†Ø·Ø§Ù‚.")),
    ("supplier-evidence", "test", "financial_reporting", "analysis",
     ("Draft a credit committee note. Exhibit C shows that overdue trade payables increased. Exhibit D lists unused bank lines but does not say whether they are committed.",
      "RÃ©digez une note au comitÃ© de crÃ©dit. La piÃ¨ce C montre une hausse des dettes fournisseurs Ã©chues. La piÃ¨ce D liste des lignes bancaires inutilisÃ©es sans prÃ©ciser si elles sont confirmÃ©es.",
      "Ø§ÙƒØªØ¨ Ù…Ø°ÙƒØ±Ø© Ù„Ù„Ø¬Ù†Ø© Ø§Ù„Ø§Ø¦ØªÙ…Ø§Ù†. ÙŠÙˆØ¶Ø­ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ C Ø§Ø±ØªÙØ§Ø¹ Ù…Ø³ØªØ­Ù‚Ø§Øª Ø§Ù„Ù…ÙˆØ±Ø¯ÙŠÙ† Ø§Ù„Ù…ØªØ£Ø®Ø±Ø©. ÙŠØ³Ø±Ø¯ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ D ØªØ³Ù‡ÙŠÙ„Ø§Øª Ù…ØµØ±ÙÙŠØ© ØºÙŠØ± Ù…Ø³Ø­ÙˆØ¨Ø© Ø¯ÙˆÙ† Ø¨ÙŠØ§Ù† Ù…Ø§ Ø¥Ø°Ø§ ÙƒØ§Ù†Øª Ù…Ù„Ø²Ù…Ø© Ù„Ù„Ø¨Ù†Ùƒ."),
     ("Overdue supplier obligations rose (Exhibit C), indicating possible liquidity pressure. Unused lines are listed (Exhibit D); their availability is unconfirmed. Obtain facility agreements and a short-term cash forecast before treating those lines as liquidity.",
      "Les dettes fournisseurs Ã©chues augmentent (piÃ¨ce C), ce qui suggÃ¨re une pression de liquiditÃ©. Des lignes inutilisÃ©es figurent en piÃ¨ce D ; leur disponibilitÃ© reste Ã  confirmer. Obtenir les contrats et une prÃ©vision de trÃ©sorerie Ã  court terme.",
      "Ø§Ø±ØªÙØ¹Øª Ù…Ø³ØªØ­Ù‚Ø§Øª Ø§Ù„Ù…ÙˆØ±Ø¯ÙŠÙ† Ø§Ù„Ù…ØªØ£Ø®Ø±Ø© (Ø§Ù„Ù…Ø³ØªÙ†Ø¯ C)ØŒ Ù…Ù…Ø§ ÙŠØ´ÙŠØ± Ø¥Ù„Ù‰ Ø¶ØºØ· Ù…Ø­ØªÙ…Ù„ Ø¹Ù„Ù‰ Ø§Ù„Ø³ÙŠÙˆÙ„Ø©. ÙŠØ³Ø±Ø¯ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ D ØªØ³Ù‡ÙŠÙ„Ø§Øª ØºÙŠØ± Ù…Ø³Ø­ÙˆØ¨Ø© Ù„Ù… ÙŠØªØ£ÙƒØ¯ ØªÙˆÙØ±Ù‡Ø§. Ø§Ø·Ù„Ø¨ Ø¹Ù‚ÙˆØ¯ Ø§Ù„ØªØ³Ù‡ÙŠÙ„Ø§Øª ÙˆØªÙˆÙ‚Ø¹Ù‹Ø§ Ù†Ù‚Ø¯ÙŠÙ‹Ø§ Ù‚ØµÙŠØ± Ø§Ù„Ø£Ø¬Ù„.")),
    ("zero-equity", "test", "uncertainty", "abstention",
     ("Financial debt is positive and book equity is zero. Report the debt-to-book-equity ratio if it can be defined.",
      "La dette financiÃ¨re est positive et les capitaux propres comptables sont nuls. Donnez le ratio dette sur capitaux propres comptables s'il est dÃ©fini.",
      "Ø§Ù„Ø¯ÙŠÙ† Ø§Ù„Ù…Ø§Ù„ÙŠ Ù…ÙˆØ¬Ø¨ ÙˆØ­Ù‚ÙˆÙ‚ Ø§Ù„Ù…Ù„ÙƒÙŠØ© Ø§Ù„Ø¯ÙØªØ±ÙŠØ© ØµÙØ±. Ø§Ø°ÙƒØ± Ù†Ø³Ø¨Ø© Ø§Ù„Ø¯ÙŠÙ† Ø¥Ù„Ù‰ Ø­Ù‚ÙˆÙ‚ Ø§Ù„Ù…Ù„ÙƒÙŠØ© Ø§Ù„Ø¯ÙØªØ±ÙŠØ© Ø¥Ø°Ø§ ÙƒØ§Ù†Øª Ù…Ø¹Ø±Ù‘ÙØ©."),
     (("A nonzero denominator; the reported equity is zero.", "Report the ratio as undefined and assess debt capacity with relevant cash-flow measures."),
      ("Un dÃ©nominateur non nul ; les capitaux propres publiÃ©s sont nuls.", "Indiquer que le ratio est indÃ©fini et examiner la capacitÃ© de remboursement avec des donnÃ©es de flux."),
      ("Ù…Ù‚Ø§Ù… ØºÙŠØ± ØµÙØ±ÙŠØ› Ø­Ù‚ÙˆÙ‚ Ø§Ù„Ù…Ù„ÙƒÙŠØ© Ø§Ù„Ù…Ø¹Ù„Ù†Ø© ØµÙØ±.", "Ø§Ø°ÙƒØ± Ø£Ù† Ø§Ù„Ù†Ø³Ø¨Ø© ØºÙŠØ± Ù…Ø¹Ø±Ù‘ÙØ© ÙˆÙ‚ÙŠÙ‘Ù… Ø§Ù„Ù‚Ø¯Ø±Ø© Ø¹Ù„Ù‰ Ø§Ù„Ø³Ø¯Ø§Ø¯ Ø¨Ù…Ù‚Ø§ÙŠÙŠØ³ Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„Ù†Ù‚Ø¯ÙŠ Ø§Ù„Ù…Ù†Ø§Ø³Ø¨Ø©."))),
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
    legacy_path = ROOT / "data" / "training" / "test.jsonl"
    legacy_bytes = legacy_path.read_bytes()
    legacy_test = [json.loads(line) for line in legacy_bytes.decode("utf-8").splitlines()]
    rows, checks = build_rows()
    validate(rows, legacy_test)
    payload = {
        f"{split}.jsonl": "".join(encode(r) + "\n" for r in rows if r["split"] == split).encode("utf-8")
        for split in SPLITS
    }
    archive = ROOT / "BoursaMind_Financial_Training_V2.zip"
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
      "Le relevÃ© de trÃ©sorerie indique des fonds bloquÃ©s en garantie d'un prÃªt. Un responsable les juge disponibles pour la paie. Ã‰valuez cette affirmation.",
      "ÙŠÙƒØ´Ù Ø¬Ø¯ÙˆÙ„ Ø§Ù„Ø®Ø²ÙŠÙ†Ø© Ø¹Ù† Ù†Ù‚Ø¯ Ù…Ù‚ÙŠÙ‘Ø¯ Ù…Ø±Ù‡ÙˆÙ† Ù„Ù…Ù‚Ø±Ø¶. ÙŠÙ‚ÙˆÙ„ Ù…Ø¯ÙŠØ± Ø¥Ù†Ù‡ Ù…ØªØ§Ø­ Ù„Ø¯ÙØ¹ Ø§Ù„Ø£Ø¬ÙˆØ±. Ù‚ÙŠÙ‘Ù… Ù‡Ø°Ø§ Ø§Ù„Ø§Ø¯Ø¹Ø§Ø¡."),
     ("The schedule identifies pledged cash. Payroll availability is unverified. Check the pledge agreement and withdrawal restrictions before counting it as available cash.",
      "Le relevÃ© identifie des fonds donnÃ©s en garantie. Leur disponibilitÃ© pour la paie reste Ã  confirmer. VÃ©rifier le contrat et les restrictions de retrait avant de les inclure dans la trÃ©sorerie disponible.",
      "ÙŠØ­Ø¯Ø¯ Ø§Ù„Ø¬Ø¯ÙˆÙ„ Ù†Ù‚Ø¯Ù‹Ø§ Ù…Ø±Ù‡ÙˆÙ†Ù‹Ø§. Ù„Ù… ÙŠØ«Ø¨Øª ØªÙˆÙØ±Ù‡ Ù„Ø¯ÙØ¹ Ø§Ù„Ø£Ø¬ÙˆØ±. Ø§ÙØ­Øµ Ø¹Ù‚Ø¯ Ø§Ù„Ø±Ù‡Ù† ÙˆÙ‚ÙŠÙˆØ¯ Ø§Ù„Ø³Ø­Ø¨ Ù‚Ø¨Ù„ Ø¥Ø¯Ø±Ø§Ø¬Ù‡ Ø¶Ù…Ù† Ø§Ù„Ù†Ù‚Ø¯ Ø§Ù„Ù…ØªØ§Ø­.")),
    ("cash-bridge", "train", "accounting", "calculation",
     ("Opening cash was {a}, operating inflow {b}, investing outflow {c} and financing inflow {d}, all in TND thousands. No other movements occurred. Compute closing cash.",
      "La trÃ©sorerie initiale vaut {a}, les entrÃ©es d'exploitation {b}, les sorties d'investissement {c} et les entrÃ©es de financement {d}, en milliers de TND. Aucun autre mouvement. Calculez la trÃ©sorerie finale.",
      "Ø¨Ù„Øº Ø§Ù„Ù†Ù‚Ø¯ Ø§Ù„Ø§ÙØªØªØ§Ø­ÙŠ {a} ÙˆØ§Ù„ØªØ¯ÙÙ‚ Ø§Ù„ØªØ´ØºÙŠÙ„ÙŠ Ø§Ù„Ø¯Ø§Ø®Ù„ {b} ÙˆØ§Ù„Ø§Ø³ØªØ«Ù…Ø§Ø±ÙŠ Ø§Ù„Ø®Ø§Ø±Ø¬ {c} ÙˆØ§Ù„ØªÙ…ÙˆÙŠÙ„ÙŠ Ø§Ù„Ø¯Ø§Ø®Ù„ {d}ØŒ Ø¨Ø¢Ù„Ø§Ù Ø§Ù„Ø¯Ù†Ø§Ù†ÙŠØ± Ø§Ù„ØªÙˆÙ†Ø³ÙŠØ©. Ù„Ø§ ØªÙˆØ¬Ø¯ Ø­Ø±ÙƒØ§Øª Ø£Ø®Ø±Ù‰. Ø§Ø­Ø³Ø¨ Ø§Ù„Ù†Ù‚Ø¯ Ø§Ù„Ø®ØªØ§Ù…ÙŠ."),
     ("Add inflows to opening cash and subtract the investing outflow.",
      "Ajouter les entrÃ©es Ã  la trÃ©sorerie initiale et retrancher la sortie d'investissement.",
      "Ø£Ø¶Ù Ø§Ù„ØªØ¯ÙÙ‚Ø§Øª Ø§Ù„Ø¯Ø§Ø®Ù„Ø© Ø¥Ù„Ù‰ Ø§Ù„Ù†Ù‚Ø¯ Ø§Ù„Ø§ÙØªØªØ§Ø­ÙŠ ÙˆØ§Ø·Ø±Ø­ Ø§Ù„ØªØ¯ÙÙ‚ Ø§Ù„Ø§Ø³ØªØ«Ù…Ø§Ø±ÙŠ Ø§Ù„Ø®Ø§Ø±Ø¬."),
     (82, 49, 71, 16), "a+b-c+d", "76", "TND_thousand"),
    ("no-credit-sales", "validation", "uncertainty", "abstention",
     ("Credit sales were zero and receivables include balances from earlier periods. Compute this period's collection days using current credit sales as the denominator, if defined.",
      "Les ventes Ã  crÃ©dit sont nulles et les crÃ©ances comprennent des soldes antÃ©rieurs. Calculez le dÃ©lai de recouvrement avec les ventes Ã  crÃ©dit courantes au dÃ©nominateur, si le ratio est dÃ©fini.",
      "Ø§Ù„Ù…Ø¨ÙŠØ¹Ø§Øª Ø§Ù„Ø¢Ø¬Ù„Ø© ØµÙØ± ÙˆØªØ´Ù…Ù„ Ø§Ù„Ø°Ù…Ù… Ø£Ø±ØµØ¯Ø© Ø³Ø§Ø¨Ù‚Ø©. Ø§Ø­Ø³Ø¨ Ø£ÙŠØ§Ù… Ø§Ù„ØªØ­ØµÙŠÙ„ Ø¨Ø§Ø³ØªØ®Ø¯Ø§Ù… Ø§Ù„Ù…Ø¨ÙŠØ¹Ø§Øª Ø§Ù„Ø¢Ø¬Ù„Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ© Ù…Ù‚Ø§Ù…Ù‹Ø§ØŒ Ø¥Ø°Ø§ ÙƒØ§Ù†Øª Ø§Ù„Ù†Ø³Ø¨Ø© Ù…Ø¹Ø±Ù‘ÙØ©."),
     (("A nonzero denominator. Current credit sales are zero.", "Report the ratio as undefined and inspect ageing of the outstanding balances."),
      ("Un dÃ©nominateur non nul. Les ventes Ã  crÃ©dit courantes sont nulles.", "Indiquer que le ratio est indÃ©fini et examiner l'anciennetÃ© des soldes."),
      ("Ù…Ù‚Ø§Ù… ØºÙŠØ± ØµÙØ±ÙŠ. Ø§Ù„Ù…Ø¨ÙŠØ¹Ø§Øª Ø§Ù„Ø¢Ø¬Ù„Ø© Ø§Ù„Ø­Ø§Ù„ÙŠØ© ØµÙØ±.", "Ø§Ø°ÙƒØ± Ø£Ù† Ø§Ù„Ù†Ø³Ø¨Ø© ØºÙŠØ± Ù…Ø¹Ø±Ù‘ÙØ© ÙˆØ§ÙØ­Øµ Ø£Ø¹Ù…Ø§Ø± Ø§Ù„Ø£Ø±ØµØ¯Ø© Ø§Ù„Ù‚Ø§Ø¦Ù…Ø©."))),
    ("insurance-exhibit", "test", "financial_reporting", "analysis",
     ("Write a credit memo. Exhibit E confirms a warehouse outage. Exhibit F shows an insurance claim filed with no insurer decision. Does the evidence establish recovery?",
      "RÃ©digez une note de crÃ©dit. La piÃ¨ce E confirme l'arrÃªt d'un entrepÃ´t. La piÃ¨ce F indique une demande d'indemnisation sans dÃ©cision de l'assureur. Le recouvrement est-il Ã©tabli ?",
      "Ø§ÙƒØªØ¨ Ù…Ø°ÙƒØ±Ø© Ø§Ø¦ØªÙ…Ø§Ù†ÙŠØ©. ÙŠØ¤ÙƒØ¯ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ E ØªÙˆÙ‚Ù Ù…Ø³ØªÙˆØ¯Ø¹. ÙŠØ¨ÙŠÙ† Ø§Ù„Ù…Ø³ØªÙ†Ø¯ F ØªÙ‚Ø¯ÙŠÙ… Ù…Ø·Ø§Ù„Ø¨Ø© ØªØ£Ù…ÙŠÙ†ÙŠØ© Ø¯ÙˆÙ† Ù‚Ø±Ø§Ø± Ù…Ù† Ø§Ù„Ù…Ø¤Ù…Ù†. Ù‡Ù„ Ø«Ø¨Øª Ø§Ù„ØªØ­ØµÙŠÙ„ØŸ"),
     ("Exhibit E confirms the outage and Exhibit F supports filing of the claim only. Recovery amount and timing remain unknown. Obtain the insurer's decision and assess liquidity without assuming proceeds.",
      "La piÃ¨ce E confirme l'arrÃªt et la piÃ¨ce F Ã©tablit uniquement le dÃ©pÃ´t de la demande. Montant et dÃ©lai restent inconnus. Obtenir la dÃ©cision de l'assureur et Ã©valuer la liquiditÃ© sans supposer d'encaissement.",
      "ÙŠØ¤ÙƒØ¯ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ E Ø§Ù„ØªÙˆÙ‚Ù ÙˆÙŠØ«Ø¨Øª Ø§Ù„Ù…Ø³ØªÙ†Ø¯ F ØªÙ‚Ø¯ÙŠÙ… Ø§Ù„Ù…Ø·Ø§Ù„Ø¨Ø© ÙÙ‚Ø·. Ù…Ø¨Ù„Øº Ø§Ù„ØªØ­ØµÙŠÙ„ ÙˆØªÙˆÙ‚ÙŠØªÙ‡ ØºÙŠØ± Ù…Ø¹Ù„ÙˆÙ…ÙŠÙ†. Ø§Ø·Ù„Ø¨ Ù‚Ø±Ø§Ø± Ø§Ù„Ù…Ø¤Ù…Ù† ÙˆÙ‚ÙŠÙ‘Ù… Ø§Ù„Ø³ÙŠÙˆÙ„Ø© Ø¯ÙˆÙ† Ø§ÙØªØ±Ø§Ø¶ Ù‚Ø¨Ø¶ Ø§Ù„ØªØ¹ÙˆÙŠØ¶.")),
)


def next_candidates():
    frozen = []
    for version in (1, 2):
        path = ROOT / f"BoursaMind_Financial_Training_V{version}.zip"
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
    path = ROOT / "BoursaMind_Financial_Training_V3.zip"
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

