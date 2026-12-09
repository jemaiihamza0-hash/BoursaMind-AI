"""Units and periods of statement pages: millimes, units declared elsewhere, header layouts."""
from datetime import date

from app.engine.statements import columns, declared_unit, page_context, statement_observations

# STA 2025 (abridged): a title line names two dates of the same year, the header line follows.
INCOME = """ETAT DE RESULTAT
Période du 1er janvier 2025 au 31 Décembre 2025
(Exprimé en Dinars Tunisien)
 Note 31/12/2025 31/12/2024
Revenus V.1 171 184 072 106 861 776
Total des produits d'exploitation 173 702 324 109 190 916
Résultat d'exploitation 16 240 529 9 197 200
Résultat net de la période 9 938 111 5 823 031
"""

# SFBT 2025 (abridged): dinars with millimes after a comma.
MILLIME_PAGE = """ETATS FINANCIERS AU 31 DECEMBRE 2025
ETAT DE RESULTAT (En dinar Tunisien)
Notes 31/12/2025 31/12/2024
Revenus 29 843 357 465,345 836 585 626,120
Autres produits d'exploitation 30 12 104 553,210 11 433 018,904
Total des produits d'exploitation 855 462 018,555 848 018 645,024
Achats consommés 31 (201 220 100,100) (199 870 450,500)
Charges de personnel 32 (88 120 330,330) (84 004 210,210)
Résultat net de l'exercice 289 565 077,415 281 004 113,017
"""


def test_title_line_with_two_dates_is_not_the_column_header():
    periods, _ = columns(INCOME)
    assert periods == [date(2025, 12, 31), date(2024, 12, 31)]
    found = {(o["metric"], o["period"]): o for o in statement_observations([(4, INCOME)])[0]}
    assert found[("operating_revenue", "2025-12-31")]["value"] == "173702324"
    assert found[("operating_revenue", "2024-12-31")]["value"] == "109190916"


def test_spaced_dates_and_headers_over_several_lines():
    assert columns("Bilan\nNotes 31/ 12/ 2025 31/ 12/ 2024\nTotal actifs 1 2")[0] == [
        date(2025, 12, 31), date(2024, 12, 31)]
    spread = "Bilan consolidé\nActifs Notes Fin Décembre\n2025\nFin Décembre\n2024\nTotal actifs 1 2"
    assert columns(spread)[0] == [date(2025, 12, 31), date(2024, 12, 31)]


def test_dinars_with_millimes_are_read_exactly():
    context = page_context(MILLIME_PAGE)
    assert context["millimes"] and context["unit_source"] == "page"
    found = {(o["metric"], o["period"]): o for o in statement_observations([(4, MILLIME_PAGE)])[0]}
    assert found[("revenue", "2025-12-31")]["value"] == "843357465.345"
    assert found[("net_income", "2024-12-31")]["value"] == "281004113.017"


def test_three_decimals_without_a_dinar_unit_on_the_page_are_not_millimes():
    page = MILLIME_PAGE.replace(" (En dinar Tunisien)", "")
    assert not page_context(page, document_unit=1)["millimes"]


def test_earnings_per_share_do_not_make_a_page_millimes():
    page = INCOME + "".join(f"Résultat par action {i} 1,694 1,385\n" for i in range(4))
    context = page_context(page)
    assert not context["millimes"] and context["scale"] == 1
    found = {(o["metric"], o["period"]): o for o in statement_observations([(4, page)])[0]}
    assert found[("operating_revenue", "2025-12-31")]["value"] == "173702324"


def test_note_table_does_not_take_the_document_unit():
    note = "Note 12 : Charges de personnel\n 31/12/2025 31/12/2024\nSalaires 454 408\nTotal 867 935\n"
    assert page_context(note, document_unit=1)["scale"] is None


def test_unit_declared_elsewhere_is_used_and_recorded():
    notes = (1, "Les états financiers sont exprimés en dinars tunisiens.")
    assert declared_unit([notes]) == 1
    assert declared_unit([notes, (2, "Montants exprimés en milliers de dinars")]) is None
    page = INCOME.replace("(Exprimé en Dinars Tunisien)\n", "")
    context = page_context(page, document_unit=1)
    assert (context["scale"], context["unit_source"]) == (1, "document")
    observations, _ = statement_observations([(4, page)], document_unit=1)
    assert observations and all("unit declared elsewhere" in (o["note"] or "") for o in observations)


def test_intermediate_management_balances_are_not_read():
    page = ("SOLDES INTERMEDIAIRES DE GESTION\n(Exprimé en Dinars Tunisien)\nPRODUITS CHARGES SOLDES\n"
            " 31/12/2024 31/12/2023 31/12/2024 31/12/2023 31/12/2024 31/12/2023\n"
            "Valeur ajoutée brute 13 473 381 9 407 679 Charge de personnel 2 407 961 2 279 310\n")
    assert statement_observations([(6, page)]) == ([], [])


def test_millime_amounts_are_answered_as_printed():
    from app.engine.answers import _printed

    assert _printed({"printed": 843357465345, "scale": 0.001}, "fr") == ("843 357 465,345", "dinars")
    assert _printed({"printed": -1611106, "scale": 0.001}, "en") == ("-1,611.106", "TND")
    assert _printed({"printed": 1594799, "scale": 1000}, "fr") == ("1 594 799", "milliers de dinars (mDT)")


def test_millime_amounts_split_at_their_comma():
    from app.engine.statements import amounts

    options, _ = amounts("Total des Produits d'Exploitation 105 974 873,371 84 631 796,833", 2, False, millimes=True)
    assert options[0] == (105974873371, 84631796833)


def test_only_the_first_millime_amount_may_carry_a_note():
    from app.engine.statements import amounts

    options, _ = amounts("TOTAL DES ACTIFS 80 676 164,310 72 893 252,594", 2, False, millimes=True)
    assert options[0] == (80676164310, 72893252594)


def test_millime_groups_spaced_twice_are_one_amount():
    from app.engine.statements import amounts

    options, _ = amounts("Total des actifs non courants 21 418 626,046 21  667 686,323", 2, False, millimes=True)
    assert options[0] == (21418626046, 21667686323)
    options, _ = amounts("Stocks 99 281 653,654 124  048 716,509", 2, False, millimes=True)
    assert options[0] == (99281653654, 124048716509)


def test_a_signed_millime_amount_carries_no_note():
    from app.engine.statements import amounts

    options, _ = amounts("Variation de trésorerie -1 066 999,209 1 623 688,923", 2, True, millimes=True)
    assert options[0][:2] == (-1066999209, 1623688923)

def test_header_repeated_as_full_dates_is_one_set_of_columns():
    page = "BILAN\n(Exprimés en dinars)\nActifs Notes 2025 2024\n31/12/2025 31/12/2024\nTotal des actifs 1 2\n"
    assert columns(page)[0] == [date(2025, 12, 31), date(2024, 12, 31)]
