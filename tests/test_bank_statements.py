"""Bank statement parsing: printed figures only, identities decide ambiguous readings."""
from decimal import Decimal

from app.ingestion.collector_financials import BankFinancials, SCHEMA, declared_scope, document_kind
from app.rag_backend.bank_statements import amounts, ratios, statement_observations
from app.rag_backend.issuers import document_issuer, issuers_in_question

# Layout of a published statement (Amen Bank 2025, figures abridged): codes, "(n-n)" notes,
# negatives in parentheses, a "(3)" note on a total.
BALANCE = """Bilan
Arrêté au 31/12/2025
(Unité : en milliers de Dinars Tunisiens)
 Notes 31/12/2025 31/12/2024
AC1 Caisse et avoirs auprès de la BCT (1-1) 702 746 612 471
AC3 Créances sur la clientèle (1-3) 7 537 806 7 299 493
AC5 Portefeuille d'investissement (1-5) 4 328 489 3 943 747
Total actifs 12 569 041 11 855 711
PA3 Dépôts et avoirs de la clientèle (2-3) 8 720 365 8 015 985
PA5 Autres passifs (2-5) 2 141 313 2 265 719
Total passifs 10 861 678 10 281 704
CP1 Capital 174 600 174 600
CP2 Réserves 1 284 111 1 169 450
CP6 Résultat de l'exercice 248 652 229 957
Total capitaux propres (3) 1 707 363 1 574 007
"""

# Charges printed without sign, bare "5.1" notes and an "Ecart" column (as BT / BNA print them).
INCOME = """Etat de résultat
Exercice clos le 31 décembre 2025
En K.TND Notes déc.-25 déc.-24 Ecart
PR1 - Intérêts et revenus assimilés 5.1 681 416 665 998 15 418
Total produits d'exploitation bancaire 681 416 665 998 15 418
CH1 - Intérêts encourus 5.5 287 863 259 938 27 925
Total charges d'exploitation bancaire 287 863 259 938 27 925
Produit net bancaire 393 553 406 060 (12 507)
PR5/CH4 - Dotations aux provisions et corrections de valeurs sur créances 5.7 52 223 33 109 19 114
CH6 - Frais de personnel 5.10 118 011 110 758 7 253
Résultat d'exploitation 223 319 262 193 (38 874)
CH11 - Impôt sur les bénéfices 5.14 73 653 78 613 (4 960)
Résultat net de l'exercice 149 666 183 580 (33 914)
"""


def by_key(observations):
    return {(o["metric"], o["period"]): o for o in observations}


def test_balance_sheet_figures_are_verified_by_identities():
    observations, checks = statement_observations([(2, BALANCE)])
    found = by_key(observations)
    assert found[("total_assets", "2025-12-31")]["value"] == "12569041000"
    assert found[("equity", "2025-12-31")]["printed"] == 1707363  # "(3)" is a note, not -3
    assert found[("loans", "2024-12-31")]["printed"] == 7299493
    assert all(o["status"] == "VERIFIED" for o in observations)
    assert all(check["holds"] for check in checks)


def test_unsigned_charges_and_notes_are_resolved_by_the_income_identities():
    observations, checks = statement_observations([(4, INCOME)])
    found = by_key(observations)
    assert found[("pnb", "2025-12-31")]["printed"] == 393553
    assert found[("banking_expenses", "2025-12-31")]["printed"] == -287863
    assert found[("cost_of_risk", "2025-12-31")]["printed"] == -52223
    assert found[("staff_costs", "2024-12-31")]["printed"] == -110758
    assert found[("net_income", "2025-12-31")]["printed"] == 149666
    assert found[("net_income", "2025-12-31")]["status"] == "VERIFIED"
    assert {check["identity"] for check in checks if check["holds"]} >= {
        "PNB = banking income + banking expenses", "PNB + operating lines = operating income",
        "operating income + other lines = net income"}


def test_inconsistent_statement_is_not_verified():
    broken = BALANCE.replace("Total actifs 12 569 041", "Total actifs 12 569 999")
    observations, _ = statement_observations([(2, broken)])
    assert by_key(observations)[("total_assets", "2025-12-31")]["status"] == "EXTRACTED"


def test_page_without_unit_or_columns_yields_nothing():
    assert statement_observations([(1, "Total actifs 12 569 041 11 855 711")]) == ([], [])


def test_amount_readings_keep_every_plausible_split():
    readings, _ = amounts("PR1 Intérêts et revenus assimilés 18 673 734 680 772", 2, False)
    assert readings[0] == (673734, 680772)  # bare note 18 dropped: columns of similar size
    assert (18673734, 680772) in readings


def test_ratios_use_only_available_operands():
    values = {("net_income", "2025"): (Decimal(100), "VERIFIED"), ("total_assets", "2025"): (Decimal(5000), "VERIFIED"),
              ("total_assets", "2024"): (Decimal(5000), "VERIFIED"), ("pnb", "2025"): (Decimal(300), "VERIFIED")}
    result = ratios(values, "2025", "2024")
    assert result["roa_pct"]["value"] == Decimal("2.00")
    assert "roe_pct" not in result and "cost_income_pct" not in result


def test_issuers_come_from_document_identity_not_body_text():
    assert document_issuer({"url": "https://x.tn/files/amen_bank_efd311225_0.pdf"}) == "AMEN"
    assert document_issuer({"url": "https://x.tn/files/tjari-etats-financiers-2025.pdf"}) == "TJARI"
    assert document_issuer({"url": "https://x.tn/files/amen-assurance-rapport.pdf"}) is None
    assert document_issuer({"url": "https://x.tn/files/rapport_annuel_siame_2025.pdf"}) == "SIAME"
    assert issuers_in_question("Compare BIAT, la Banque de Tunisie et Attijari bank") == ["BIAT", "TJARI", "BT"]
    assert issuers_in_question("Banque de Tunisie et des Emirats") == ["BTE"]
    assert declared_scope({"url": "https://x.tn/bna_bank_efc311225.pdf"}) == "consolidated"
    assert document_kind({"url": "https://x.tn/rapport_annuel_2025_bte.pdf"}) == "annual_report"


def test_comparison_requires_compatible_periods(tmp_path):
    import sqlite3

    database = tmp_path / "collector_financials.sqlite"
    db = sqlite3.connect(database)
    db.executescript(SCHEMA)
    rows = [("AMEN", "total_assets", "2025-12-31", "12569041000"), ("AMEN", "total_assets", "2024-12-31", "11855711000"),
            ("AMEN", "net_income", "2025-12-31", "248652000"),
            ("BT", "total_assets", "2025-12-31", "8884449000"), ("BT", "total_assets", "2024-12-31", "8200000000"),
            ("BT", "net_income", "2025-12-31", "190265000"),
            ("UBCI", "total_assets", "2024-12-31", "5000000000")]
    for issuer, metric, period, value in rows:
        db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            issuer, metric, "balance_sheet", "standalone", period, value, int(value) // 1000, 1000, "TND",
            "VERIFIED", 1, "raw", None, "statements", "doc", "v1", "sha", "https://x.tn/a.pdf", None))
    db.commit()
    db.close()
    result = BankFinancials(database).compare(["AMEN", "BT", "UBCI", "BTL"], "2025")
    assert [bank["issuer"] for bank in result["banks"]] == ["AMEN", "BT"]
    assert {item["issuer"] for item in result["excluded"]} == {"UBCI", "BTL"}
    assert [code for code, _ in result["rankings"]["roa_pct"]] == ["BT", "AMEN"]  # 2.23% vs 2.04%


def test_consolidated_group_net_income_excludes_minority_interests():
    # STB 2025 consolidated layout: total result, then minority share, then group result.
    page = """Etat de résultat consolidé
(Unité : Mille Dinars)
 Notes 2025 2024 Variation %
Arrêté au 31 décembre 2025
Résultat d'exploitation 128 016 151 389 (23 373) (15,4%)
CH11 - Impôt sur les bénéfices (*) 8.12 (42 163) (36 982) (5 181) (14,0%)
Résultat net de l'exercice (*) 85 853 114 407 (28 554) (25,0%)
PR9-CH10 - Intérêts minoritaires dans le résultat * 27 110 23 304 3 806 16,3%
Résultat Net consolidé de l'exercice (*) 58 743 91 103 (32 360) (35,5%)
Produit Net Bancaire 743 423 689 336 54 087 7,8%
"""
    found = by_key(statement_observations([(5, page)])[0])
    assert found[("net_income", "2025-12-31")]["printed"] == 85853
    assert found[("net_income_group", "2025-12-31")]["printed"] == 58743
    assert found[("net_income_group", "2025-12-31")]["status"] == "VERIFIED"
