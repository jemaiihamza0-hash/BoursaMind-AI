"""Conservative SWOT: verified calculated observations plus expressly hypothetical scenarios."""
from .schemas import FinancialInput, FinancialResult, SWOTItem, SWOTResult
from .ollama_client import MODEL


def generate_swot(data: FinancialInput, result: FinancialResult) -> SWOTResult:
    m = result.metrics
    strengths: list[SWOTItem] = []
    weaknesses: list[SWOTItem] = []
    if m["revenue_growth_pct"] > 0:
        strengths.append(SWOTItem(claim="Revenue increased over the provided periods.", evidence_type="unverified_client_inputs", evidence=f"Revenue growth: {m['revenue_growth_pct']}% (based on supplied figures)."))
    elif m["revenue_growth_pct"] < 0:
        weaknesses.append(SWOTItem(claim="Revenue declined over the provided periods.", evidence_type="unverified_client_inputs", evidence=f"Revenue growth: {m['revenue_growth_pct']}% (based on supplied figures)."))
    if m["net_profit_margin_pct"] > 0:
        strengths.append(SWOTItem(claim="The company reports positive net profitability.", evidence_type="unverified_client_inputs", evidence=f"Net profit margin: {m['net_profit_margin_pct']}%. This alone does not establish sector superiority."))
    elif m["net_profit_margin_pct"] < 0:
        weaknesses.append(SWOTItem(claim="The company reports a net loss relative to revenue.", evidence_type="unverified_client_inputs", evidence=f"Net profit margin: {m['net_profit_margin_pct']}%."))
    opportunities = [SWOTItem(claim="Further growth could be possible if demand and capacity support expansion.", evidence_type="hypothesis", evidence="Not validated: requires sector, competitive and capacity data.")]
    threats = [SWOTItem(claim="Financing costs or reduced cash flow could increase debt-servicing risk.", evidence_type="hypothesis", evidence="Not validated: requires loan terms, interest rates, debt maturities and cash-flow statements.")]
    return SWOTResult(
        company=data.company, metrics=m,
        strengths=strengths, weaknesses=weaknesses,
        opportunities=opportunities, threats=threats,
        limitations=["No company-specific assertions beyond the supplied figures.", "SWOT opportunities and threats are hypothetical until corroborated by documents.", "No recommendation to buy, sell, or hold without price, valuation and risk evidence."] + result.validation_warnings,
        model="deterministic SWOT v0.1; LLM narrative intentionally disabled until grounding tests",
        source_references=data.source_references,
    )
