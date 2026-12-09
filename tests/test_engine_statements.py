"""Bank statement parsing: printed figures only, identities decide ambiguous readings."""
from decimal import Decimal

from app.engine.store import SCHEMA, Financials, declared_closing, declared_scope, document_kind
from app.engine.statements import amounts, ratios, statement_observations
from app.issuers import document_issuer, issuers_in_question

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


def _store(tmp_path, rows, lines=()):
    import sqlite3

    database = tmp_path / "collector_financials.sqlite"
    db = sqlite3.connect(database)
    db.executescript(SCHEMA)
    for issuer, metric, period, value, *rest in rows:
        status, document, closing = (rest + ["VERIFIED", "doc", None])[:3] if rest else ("VERIFIED", "doc", None)
        db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            issuer, "bank", "bank", metric, "balance_sheet", "standalone", period, "header", value,
            int(value) // 1000, 1000, "TND", status, 1, "raw", None, "statements", closing, document, "v1", "sha",
            f"https://x.tn/{document}.pdf", None))
    for issuer, period, label, value in lines:
        db.execute("INSERT INTO line_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            issuer, "company", "standalone", period, 2, label, None, value, int(value) // 1000, 1000, None, "raw",
            "doc", "v1", "https://x.tn/doc.pdf"))
    for issuer, sector in {(row[0], "bank") for row in rows} | {(line[0], "company") for line in lines}:
        db.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            "doc", "v1", issuer, 1, sector, sector, "statements", "standalone", None, "https://x.tn/doc.pdf", None,
            3, 2, 0, 0, 0, "[]"))
    db.commit()
    db.close()
    return Financials(database)


def test_comparison_requires_compatible_periods(tmp_path):
    store = _store(tmp_path, [
        ("AMEN", "total_assets", "2025-12-31", "12569041000"), ("AMEN", "total_assets", "2024-12-31", "11855711000"),
        ("AMEN", "net_income", "2025-12-31", "248652000"),
        ("BT", "total_assets", "2025-12-31", "8884449000"), ("BT", "total_assets", "2024-12-31", "8200000000"),
        ("BT", "net_income", "2025-12-31", "190265000"),
        ("UBCI", "total_assets", "2024-12-31", "5000000000")])
    result = store.compare(["AMEN", "BT", "UBCI", "BTL"], "2025")
    assert [item["issuer"] for item in result["issuers"]] == ["AMEN", "BT"]
    assert {item["issuer"] for item in result["excluded"]} == {"UBCI", "BTL"}
    assert [code for code, _ in result["rankings"]["roa_pct"]] == ["BT", "AMEN"]  # 2.23% vs 2.04%
    sector = store.sector_analysis("bank", "2025")
    assert sector["covered"] == ["AMEN", "BT"] and sector["ratios"]["roa_pct"]["count"] == 2
    assert sector["metrics"]["total_assets"]["sum"] == 12569041000 + 8884449000


def test_store_corroborates_and_reports_disagreements(tmp_path):
    # The 2024 column of the 2025 statement equals the 2024 statement's own figure: corroborated.
    # A third document printing another verified figure is a conflict, never silently dropped.
    store = _store(tmp_path, [
        ("BTL", "total_assets", "2024-12-31", "1000000", "VERIFIED", "ef2024", "2024-12-31"),
        ("BTL", "total_assets", "2024-12-31", "1000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BTL", "total_assets", "2024-12-31", "1200000", "VERIFIED", "report", None),
        ("BTL", "total_assets", "2025-12-31", "1100000", "VERIFIED", "ef2025", "2025-12-31")])
    history = store.history("BTL")["series"]["total_assets"]
    assert [(p["period"], p["value"], p["corroborated_by"]) for p in history] == [
        ("2024-12-31", 1000000.0, 2), ("2025-12-31", 1100000.0, 1)]
    assert history[1]["change_pct"] == 10.0
    issues = store.inconsistencies("BTL")["disagreements"]
    assert [(d["period"], d["other"], d["severity"]) for d in issues] == [("2024-12-31", "1200000", "conflict")]
    assert history[0]["contested"] and not history[1]["contested"]


def test_contested_figure_is_flagged_and_left_out_of_ratios(tmp_path):
    store = _store(tmp_path, [
        ("BTL", "net_income", "2025-12-31", "50000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BTL", "net_income", "2025-12-31", "60000", "VERIFIED", "report", None),
        ("BTL", "total_assets", "2025-12-31", "1100000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BTL", "equity", "2025-12-31", "200000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BTL", "total_assets", "2024-12-31", "1000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BTL", "equity", "2024-12-31", "180000", "VERIFIED", "ef2025", "2025-12-31")])
    profile = store.profile("BTL", "2025")
    assert profile["metrics"]["net_income"]["contested"] is True
    assert "equity_to_assets_pct" in profile["ratios"]
    assert not any(name in profile["ratios"] for name in ("roa_pct", "roe_pct"))  # need net income


def test_statement_lines_are_searchable(tmp_path):
    store = _store(tmp_path, [], lines=[("SFBT", "2025-12-31", "chiffre d'affaires", "1500000"),
                                        ("SFBT", "2025-12-31", "achats consommes", "700000")])
    assert [line["label"] for line in store.search_lines("Chiffre d'Affaires")] == ["chiffre d'affaires"]
    assert store.statements("SFBT", "2025")["line_count"] == 2
    assert declared_closing({"url": "https://x.tn/btl_efd311225.pdf"}).isoformat() == "2025-12-31"
    assert declared_closing({"url": "https://x.tn/sits-etats-financiers-31-12-2024.pdf"}).isoformat() == "2024-12-31"
    assert declared_closing({"url": "https://x.tn/rapport.pdf"}) is None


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


def arabic_documents():
    import json
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "collector_btl_arabic.json"
    return json.loads(fixture.read_text(encoding="utf-8"))["documents"]


def test_arabic_statements_from_collector_text_are_verified():
    """BTL publishes in Arabic: codes إيراد/عبء/أصل/خصم, glued minus signs, unit "الوحدة: دينار
    تونسي", and column years stored in visual order ("5202"); the document closing date sets the
    columns and every figure must still pass its accounting identity."""
    from datetime import date

    documents = arabic_documents()
    pages = [(page["page"], page["text"]) for page in documents["btl_efd311225"]["pages"]]
    observations, checks = statement_observations(pages, date(2025, 12, 31))
    assert checks and all(check["holds"] for check in checks)
    values = {(o["metric"], o["period"]): (int(o["value"]), o["status"], o["period_source"]) for o in observations}
    assert values[("pnb", "2025-12-31")] == (55599727, "VERIFIED", "document")
    assert values[("net_income", "2025-12-31")] == (1345413, "VERIFIED", "document")
    assert values[("staff_costs", "2025-12-31")] == (-25776609, "VERIFIED", "document")
    assert values[("equity", "2024-12-31")] == (-77786290, "VERIFIED", "document")
    assert values[("total_assets", "2025-12-31")][:2] == (2371479140, "VERIFIED")


def test_arabic_prior_column_matches_the_previous_years_own_statement():
    from datetime import date

    documents = arabic_documents()
    current, _ = statement_observations(
        [(p["page"], p["text"]) for p in documents["btl_efd311225"]["pages"]], date(2025, 12, 31))
    previous, _ = statement_observations(
        [(p["page"], p["text"]) for p in documents["btl_efd311224"]["pages"]], date(2024, 12, 31))
    prior = {o["metric"]: o["value"] for o in current if o["period"] == "2024-12-31"}
    own = {o["metric"]: o["value"] for o in previous if o["period"] == "2024-12-31"}
    shared = set(prior) & set(own)
    assert len(shared) >= 12 and all(prior[m] == own[m] for m in shared)


def test_arabic_consolidated_group_share_after_minorities():
    from datetime import date

    pages = [(p["page"], p["text"]) for p in arabic_documents()["btl_efc311225"]["pages"]]
    observations, _ = statement_observations(pages, date(2025, 12, 31))
    values = {(o["metric"], o["period"]): (int(o["value"]), o["status"]) for o in observations}
    assert {o["scope"] for o in observations} == {"consolidated"}
    assert values[("net_income", "2025-12-31")] == (828396, "VERIFIED")
    assert values[("net_income_group", "2025-12-31")] == (828253, "VERIFIED")


def test_arabic_digits_and_separators_are_normalized():
    from app.engine.statements import latin_codes, normalize

    assert normalize("١٢٣٬٤٥٦٫٧ ـ ۹") == "123 456,7  9"
    assert latin_codes("عمولات دائنة إيراد 2") == "عمولات دائنة PR2"
    assert amounts(latin_codes("مصاريف الأعوان  عبء 6 -25 776 609 -27 143 919"), 2, False)[0][0] == (-25776609, -27143919)


def test_figure_questions_are_answered_by_the_engine(tmp_path):
    from app.engine.answers import financial_answer, language, requested

    store = _store(tmp_path, [
        ("BIAT", "pnb", "2025-12-31", "1100000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BIAT", "pnb", "2024-12-31", "1000000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BIAT", "net_income", "2025-12-31", "300000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BIAT", "equity", "2025-12-31", "2000000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("BIAT", "equity", "2024-12-31", "1800000000", "VERIFIED", "ef2025", "2025-12-31"),
        ("STB", "pnb", "2025-12-31", "700000000", "VERIFIED", "stb2025", "2025-12-31")])
    assert requested("Résultat net part du groupe de la BIAT")[0] == ["net_income_group"]
    assert requested("taux du coût du risque")[:2] == ([], ["cost_of_risk_pct"])
    assert [language(q) for q in ("Compare le PNB de la BIAT", "What was BIAT net income?", "الناتج البنكي الصافي")] == [
        "fr", "en", "ar"]

    answer = financial_answer(store, "Évolution du PNB de la BIAT en 2025", ["BIAT"], {2025})
    assert answer["status"] == "computed_answer"
    assert "1 100 000 milliers de dinars" in answer["answer"] and "+10,00 %" in answer["answer"]
    assert answer["citations"][0]["source"] == "https://x.tn/ef2025.pdf"

    roe = financial_answer(store, "What is the ROE of BIAT for 2025?", ["BIAT"], {2025})
    assert roe["figures"][0]["value"] == 15.79  # 300 / average(2000, 1800)
    assert "computed by the financial engine" in roe["answer"]

    ranking = financial_answer(store, "Compare le PNB de la BIAT et de la STB en 2025", ["BIAT", "STB"], {2025})
    assert ranking["ranking"] == ["BIAT", "STB"]
    # No indicator, unknown period or issuer without figures: the documentary path answers.
    assert financial_answer(store, "Stratégie de la BIAT", ["BIAT"], {2025}) is None
    assert financial_answer(store, "PNB de la BIAT en 2019", ["BIAT"], {2019}) is None


def test_half_year_is_not_the_prior_of_a_year_end(tmp_path):
    store = _store(tmp_path, [("BIAT", "equity", "2025-12-31", "2367818000"), ("BIAT", "equity", "2025-06-30", "2228186000"),
                              ("BIAT", "equity", "2024-12-31", "2226391000"), ("BIAT", "net_income", "2025-12-31", "385264000")])
    profile = store.profile("BIAT", "2025")
    assert profile["prior_period"] == "2024-12-31"
    assert profile["ratios"]["roe_pct"]["value"] == 16.77  # 385 264 / average(2 367 818, 2 226 391)
    points = store.history("BIAT")["series"]["equity"]
    assert [p["change_pct"] for p in points] == [None, None, 6.35]


def test_arabic_clitics_do_not_hide_the_issuer():
    from app.evaluation import normalised
    from app.issuers import issuers_in_question

    assert issuers_in_question("ما هو مجموع الأصول للبنك التونسي الليبي سنة 2025؟") == ["BTL"]
    assert normalised("1 460 759 246 ; 1,473,346,590 ; (282 710) ; 16,77 %") == "1460759246 ; 1473346590 ; -282710 ; 16.77 %"
