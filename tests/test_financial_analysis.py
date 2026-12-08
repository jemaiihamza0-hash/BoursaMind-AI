import json
import unittest

from app.evidence.evidence_guard import expected_results
from app.rag.rag_integration import financial_analysis, revenue_growth


DIGEST = "a" * 64


def observation(company, period, metric, value, **extra):
    row = {"id": f"{company}-{period}-{metric}", "company": company, "period": period,
           "scope": "standalone", "metric": metric, "value": value, "unit": "money",
           "currency": "TND", "scale": 1000, "status": "VERIFIED",
           "statement": "income_statement",
           "source": {"filename": f"{company}-{period}.pdf", "page": 4,
                      "document_hash": DIGEST, "method": "table"}}
    row.update(extra)
    return row


class Client:
    def __init__(self, rows):
        self.rows = rows

    def observations(self, company, period, scope, statement=None):
        return iter(self.rows.get((company, period), ()))


def deterministic_provider(system, user):
    package = json.loads(user)["package"]
    results = []
    for operation, refs, value, kind, _ in expected_results(package):
        results.append({"refs": refs, "value": str(float(value)) if kind not in ("date", "reference") else value,
                        "unit": kind})
    return json.dumps({"results": results})


class FinancialAnalysisTests(unittest.TestCase):
    def test_schema_retry_still_rejects_fabricated_refs(self):
        for fabricate in (False, True):
            with self.subTest(fabricate=fabricate):
                calls = []

                def provider(system, user):
                    calls.append(system)
                    if len(calls) == 1:
                        return '{"results": ['
                    results = json.loads(deterministic_provider(system, user))
                    if fabricate:
                        results["results"][0]["refs"][0] = "invented"
                    return json.dumps(results)

                result = financial_analysis(
                    "Calculate four ratios", Client(self.rows), provider, language="en",
                    companies=["SIAME"], scope="standalone", periods=["2024-12-31"],
                    ratios=["net_profit_margin", "operating_margin", "current_ratio",
                            "operating_cash_flow_margin"],
                )
                self.assertEqual(len(calls), 2)
                self.assertEqual(result["status"], "rejected" if fabricate else "verified")
                if fabricate:
                    self.assertEqual(result["reason"], "unsupported_reference_or_unit")

    def setUp(self):
        self.rows = {
            ("SIAME", "2023-12-31"): [observation("SIAME", "2023-12-31", "revenue", "100"),
                                        observation("SIAME", "2023-12-31", "net_income", "10"),
                                        observation("SIAME", "2023-12-31", "operating_income", "10"),
                                        observation("SIAME", "2023-12-31", "operating_cash_flow", "10"),
                                        observation("SIAME", "2023-12-31", "current_assets", "30"),
                                        observation("SIAME", "2023-12-31", "current_liabilities", "15"),
                                        observation("SIAME", "2023-12-31", "equity", "40"),
                                        observation("SIAME", "2023-12-31", "assets", "80")],
            ("SIAME", "2024-12-31"): [observation("SIAME", "2024-12-31", "revenue", "120"),
                                        observation("SIAME", "2024-12-31", "net_income", "12"),
                                        observation("SIAME", "2024-12-31", "operating_income", "18"),
                                        observation("SIAME", "2024-12-31", "operating_cash_flow", "15"),
                                        observation("SIAME", "2024-12-31", "current_assets", "50"),
                                        observation("SIAME", "2024-12-31", "current_liabilities", "25"),
                                        observation("SIAME", "2024-12-31", "equity", "60"),
                                        observation("SIAME", "2024-12-31", "assets", "100")],
        }

    def test_all_non_debt_calculations(self):
        result = financial_analysis("Calculate", Client(self.rows), deterministic_provider, language="en",
            companies=["SIAME"], scope="standalone", periods=["2023-12-31", "2024-12-31"],
            ratios=["revenue_growth", "net_profit_margin", "operating_margin", "current_ratio",
                    "operating_cash_flow_margin", "roe", "roa"], comparable=True)
        self.assertEqual(result["status"], "verified")
        self.assertEqual([f["value"] for f in result["findings"]],
                         ["20", "10", "10", "10", "15", "2", "2", "10", "12.5", "24", "13.33"])
        for finding, balance_metric in zip(result["findings"][-2:], ("equity", "assets")):
            self.assertEqual([(ref["metric"], ref["period"]) for ref in finding["evidence"]],
                             [("net_income", "2024-12-31"), (balance_metric, "2023-12-31"),
                              (balance_metric, "2024-12-31")])
        self.assertTrue(all(f["evidence"][0]["verification_status"] == "VERIFIED"
                            for f in result["findings"]))

    def test_legacy_growth_and_negative_baseline_refusal(self):
        rows = dict(self.rows)
        rows[("SIAME", "2023-12-31")] = [observation("SIAME", "2023-12-31", "revenue", "-1")]
        result = revenue_growth("Growth?", Client(rows), deterministic_provider, language="en", company="SIAME",
                                scope="standalone", prior="2023-12-31", current="2024-12-31", comparable=True)
        self.assertEqual((result["status"], result["reason"]),
                         ("insufficient_evidence", "negative_growth_baseline"))

    def test_missing_sfbt_and_unverified_are_refused(self):
        missing = financial_analysis("Margin", Client(self.rows), deterministic_provider, language="fr",
            companies=["SFBT"], scope="standalone", periods=["2024-12-31"],
            ratios=["net_profit_margin"])
        self.assertEqual((missing["status"], missing["reason"]),
                         ("insufficient_evidence", "missing_verified_net_income"))
        rows = {("SFBT", "2024-12-31"): [dict(observation("SFBT", "2024-12-31", "net_income", "10"),
                                               status="REVIEW"),
                                               observation("SFBT", "2024-12-31", "revenue", "100")]}
        unverified = financial_analysis("Margin", Client(rows), deterministic_provider, language="en",
            companies=["SFBT"], scope="standalone", periods=["2024-12-31"],
            ratios=["net_profit_margin"])
        self.assertEqual(unverified["status"], "insufficient_evidence")

    def test_zero_denominator_duplicate_conflict_and_debt_definition(self):
        rows = dict(self.rows)
        rows[("SIAME", "2024-12-31")] = list(rows[("SIAME", "2024-12-31")]) + [
            observation("SIAME", "2024-12-31", "current_liabilities", "0")]
        conflict = financial_analysis("Ratio", Client(rows), deterministic_provider, language="en",
            companies=["SIAME"], scope="standalone", periods=["2024-12-31"], ratios=["current_ratio"])
        self.assertEqual(conflict["reason"], "contradictory_verified_current_liabilities")
        debt = financial_analysis("D/E", Client(self.rows), deterministic_provider, language="ar",
            companies=["SIAME"], scope="standalone", periods=["2024-12-31"], ratios=["debt_to_equity"])
        self.assertEqual((debt["status"], debt["reason"]), ("needs_review", "ambiguous_debt_definition"))

    def test_comparison_needs_explicit_compatibility(self):
        result = financial_analysis("Compare", Client(self.rows), deterministic_provider, language="en",
            companies=["SIAME"], scope="standalone", periods=["2023-12-31", "2024-12-31"],
            ratios=["net_profit_margin"], comparable=False)
        self.assertEqual((result["status"], result["reason"]),
                         ("needs_review", "comparison_compatibility_not_confirmed"))


if __name__ == "__main__":
    unittest.main()


def test_multilingual_units_and_guard_text_are_valid_utf8():
    # Regression (M02): app/ copies held cp1252 mojibake, so Arabic units never matched.
    from app.ai.evaluate import unit
    from app.evidence import evidence_guard

    assert unit("بآلاف الدنانير التونسية") == "TND_thousand"
    assert unit("دينار تونسي") == "TND"
    assert unit("٪") == "percent"
    for path in ("app/ai/evaluate.py", "app/evidence/evidence_guard.py", "app/data/build_dataset.py"):
        text = open(path, encoding="utf-8").read()
        assert not any(marker in text for marker in ("Ã©", "Ø§", "Ù„")), path
    assert "تعامل مع الأدلة" in json.dumps(vars(evidence_guard), default=str, ensure_ascii=False)
