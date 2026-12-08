"""Authenticated, evidence-guarded financial ratio analysis for BoursaMind-RAG."""

import argparse
import hashlib
import json
import os
import re
from datetime import date
from decimal import Decimal
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.evidence.evidence_guard import generate, magnitude, ollama_provider, outcome


class SourceError(ValueError):
    """A safe error code suitable for CLI output."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ObservationClient:
    """Small read-only client for the authenticated RAG control API."""

    def __init__(self, base_url, token, timeout=10):
        parts = urlsplit(base_url)
        if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
            or (parts.scheme != "https" and
                (parts.scheme != "http" or parts.hostname not in {"localhost", "127.0.0.1", "::1"}))):
            raise SourceError("invalid_rag_base_url")
        if not token or any(c.isspace() for c in token):
            raise SourceError("missing_or_invalid_rag_bearer")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())

    def contract_calculation(self, company, period, scope, metric_id):
        from app.rag.rag_integration import fetch_contract_calculation

        return fetch_contract_calculation(self, company, period, scope, metric_id)

    def observations(self, company, period, scope, statement=None):
        for offset in range(0, 2500, 25):
            parameters = {"issuer": company, "year": period[:4], "scope": scope,
                          "status": "VERIFIED", "offset": offset}
            if statement:
                parameters["statement"] = statement
            request = Request(f"{self.base_url}/admin/control/observations?{urlencode(parameters)}",
                              headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    body = response.read(2_000_001)
                    if len(body) > 2_000_000:
                        raise SourceError("rag_response_too_large")
                    payload = json.loads(body, parse_float=Decimal)
            except HTTPError as error:
                code = "rag_authentication_failed" if error.code in (401, 403) else f"rag_http_{error.code}"
                raise SourceError(code) from error
            except OSError as error:
                raise SourceError("rag_service_unavailable") from error
            except json.JSONDecodeError as error:
                raise SourceError("invalid_rag_response") from error
            if (not isinstance(payload, dict) or not isinstance(payload.get("items"), list)
                or type(payload.get("more")) is not bool or len(payload["items"]) > 25
                or not all(isinstance(item, dict) for item in payload["items"])):
                raise SourceError("invalid_rag_response")
            yield from payload["items"]
            if not payload["more"]:
                return
        raise SourceError("rag_pagination_limit")


def _metadata(row, *names):
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value
    return None


def map_observation(row):
    """Map one VERIFIED RAG money observation while retaining its provenance."""
    if row.get("status") != "VERIFIED":
        raise SourceError("unverified_observation")
    if row.get("scope") not in ("standalone", "consolidated"):
        raise SourceError("ambiguous_scope")
    scale = row.get("scale")
    if row.get("unit") != "money" or row.get("currency") != "TND" or type(scale) is not int or scale <= 0:
        raise SourceError("unknown_currency_or_scale")
    source = row.get("source")
    if not isinstance(source, dict):
        raise SourceError("missing_source_provenance")
    filename, page, digest = (source.get(key) for key in ("filename", "page", "document_hash"))
    if (not isinstance(filename, str) or not filename.strip() or not filename.isprintable()
        or type(page) is not int or page < 1 or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        raise SourceError("missing_document_or_page")
    if not all(isinstance(row.get(key), str) and row[key] for key in ("company", "period", "metric")):
        raise SourceError("invalid_observation_identity")
    try:
        magnitude(row.get("value"))
        date.fromisoformat(row["period"])
    except (ValueError, TypeError) as error:
        raise SourceError("invalid_observation_value") from error
    locator = json.dumps([digest, page, source.get("bbox"), row["company"], row["period"], row["scope"],
                          row["metric"], str(row["value"])], default=str, separators=(",", ":"))
    mapped = {
        "id": "rag-" + hashlib.sha256(locator.encode()).hexdigest(), "source": digest,
        "entity": row["company"], "period": row["period"], "scope": row["scope"],
        "metric": row["metric"], "value": str(row["value"]), "unit": "TND",
        "currency": "TND", "source_scale": scale, "document": filename, "page": page,
        "verification_status": row["status"],
    }
    optional = {"statement": row.get("statement"),
                "reporting_duration": _metadata(row, "reporting_duration", "duration"),
                "metric_definition": _metadata(row, "metric_definition", "definition"),
                "debt_definition": row.get("debt_definition"),
                "extraction_method": source.get("method"), "original_id": row.get("id")}
    mapped.update({key: value for key, value in optional.items() if isinstance(value, str) and value})
    bbox = source.get("bbox")
    if isinstance(bbox, list) and len(bbox) == 4:
        mapped["bbox"] = [str(coordinate) for coordinate in bbox]
    return mapped


RATIO_SPECS = {
    "net_profit_margin": ("percent", ("net_income", "revenue")),
    "operating_margin": ("percent", ("operating_income", "revenue")),
    "current_ratio": ("ratio", ("current_assets", "current_liabilities")),
    "debt_to_equity": ("ratio", ("debt", "equity")),
    "operating_cash_flow_margin": ("percent", ("operating_cash_flow", "revenue")),
    "roe": ("return_on_average", ("net_income", "equity")),
    "roa": ("return_on_average", ("net_income", "assets")),
}


def _safe_period(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError
    return parsed


def fetch_contract_calculation(client, company, period, scope, metric_id):
    from app.rag_backend.financial_models import CalculationResult

    parameters = urlencode(dict(company=company, period=period, scope=scope, metric_id=metric_id))
    request = Request(f"{client.base_url}/admin/control/financial-calculation?{parameters}",
                      headers={"Authorization": f"Bearer {client.token}", "Accept": "application/json"})
    try:
        with client.opener.open(request, timeout=client.timeout) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise SourceError("rag_response_too_large")
        result = CalculationResult.model_validate_json(body)
        if (result.metric_id, result.period.isoformat(), result.scope) != (metric_id, period, scope):
            raise SourceError("invalid_rag_response")
        if any(row.company.upper() != company for row in result.operands):
            raise SourceError("invalid_rag_response")
        return result
    except HTTPError as error:
        raise SourceError(f"rag_http_{error.code}") from error
    except OSError as error:
        raise SourceError("rag_service_unavailable") from error
    except ValueError as error:
        raise SourceError("invalid_rag_response") from error


def contract_analysis(question, client, provider, language, companies, scope, periods, ratios,
                      *, guard_generate):
    from decimal import ROUND_HALF_EVEN
    from app.rag_backend.financial_models import FINANCIAL_INDICATORS

    aliases = {"revenue_growth": "revenue_growth_pct", "net_profit_margin": "net_profit_margin_pct",
               "operating_margin": "operating_margin_pct",
               "operating_cash_flow_margin": "operating_cash_flow_margin_pct",
               "roe": "roe_pct", "roa": "roa_pct"}
    evidence, checks, calculations = [], [], []
    try:
        for company in companies:
            for ratio in ratios:
                metric = aliases.get(ratio, ratio)
                for period in (periods[-1:] if ratio in {"revenue_growth", "roe", "roa"} else periods):
                    result = client.contract_calculation(company, period, scope, metric)
                    calculations.append(result.model_dump(mode="json"))
                    if result.status != "available":
                        return outcome(language, "insufficient_evidence", result.status) | {
                            "contract_calculations": calculations,
                        }
                    if (result.evidence_status != "verified_calculation" or not result.sources
                            or result.value is None or result.formula_version != FINANCIAL_INDICATORS[metric].formula_version):
                        return outcome(language, "insufficient_evidence", "unverified_input")
                    if ratio in {"revenue_growth", "roe", "roa"} and any(
                            row.period_end.isoformat() != periods[-2] for row in result.operands
                            if row.name.endswith(("_prior", "_open"))):
                        return outcome(language, "insufficient_evidence", "incompatible_period")
                    ref = f"calc-{len(evidence)}"
                    source = result.sources[0]
                    unit = {"money": result.currency, "multiple": "ratio", "percent": "percent"}[result.unit]
                    value = result.value if result.unit == "money" else result.value.quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                    evidence.append(dict(id=ref, source=source.document_hash, entity=company,
                                         period=period, scope=scope, metric=metric, value=str(value),
                                         unit=unit, document=source.filename, page=source.page))
                    checks.append({"operation": "fact", "refs": [ref]})
    except SourceError as error:
        return outcome(language, "insufficient_evidence", str(error))
    response = guard_generate(question, {"language": language, "evidence": evidence, "checks": checks}, provider)
    response["contract_calculations"] = calculations
    if response["status"] == "verified":
        response["evidence_status"] = "verified_calculation"
    return response


def _select(rows, company, period, scope, metric):
    candidates = [map_observation(row) for row in rows
                  if (row.get("company"), row.get("period"), row.get("scope"), row.get("metric"),
                      row.get("status")) == (company, period, scope, metric, "VERIFIED")]
    if not candidates:
        raise SourceError(f"missing_verified_{metric}")
    if len({magnitude(item["value"]) for item in candidates}) != 1:
        raise SourceError(f"contradictory_verified_{metric}")
    unique = {item["id"]: item for item in candidates}
    return sorted(unique.values(), key=lambda item: (item["document"], item["page"], item["id"]))


def financial_analysis(question, client, provider, *, language, companies, scope, periods,
                       ratios, comparable=False, debt_definition=None):
    """Calculate requested ratios and comparisons from authenticated observations only."""
    if (language not in ("en", "fr", "ar") or not isinstance(question, str) or not question.strip()
        or not companies or not periods or scope not in ("standalone", "consolidated")
        or any(re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,31}", c) is None for c in companies)
        or not ratios or any(r not in (*RATIO_SPECS, "revenue_growth") for r in ratios)):
        return outcome(language if language in ("en", "fr", "ar") else "en", "rejected",
                       "invalid_financial_query")
    try:
        parsed_periods = [_safe_period(period) for period in periods]
    except (ValueError, TypeError):
        return outcome(language, "rejected", "invalid_financial_periods")
    if len(set(companies)) != len(companies) or len(set(periods)) != len(periods):
        return outcome(language, "rejected", "duplicate_comparison_member")
    if (len(companies) > 1 or len(periods) > 1) and comparable is not True:
        return outcome(language, "needs_review", "comparison_compatibility_not_confirmed")
    if "revenue_growth" in ratios and (len(periods) != 2 or parsed_periods[1] <= parsed_periods[0]):
        return outcome(language, "needs_review", "revenue_growth_requires_ordered_prior_and_current_periods")
    if any(r in ("roe", "roa") for r in ratios) and (len(periods) < 2 or parsed_periods[-1] <= parsed_periods[-2]):
        return outcome(language, "needs_review", "average_balance_periods_unavailable")
    if "debt_to_equity" in ratios and not debt_definition:
        return outcome(language, "needs_review", "ambiguous_debt_definition")

    if callable(getattr(client, "contract_calculation", None)):
        from app.rag.rag_integration import contract_analysis

        return contract_analysis(question, client, provider, language, companies, scope, periods, ratios,
                                 guard_generate=generate)

    cache, evidence, checks = {}, {}, []
    try:
        for company in companies:
            for period in periods:
                cache[(company, period)] = list(client.observations(company, period, scope))

        def fact(company, period, metric):
            selected = _select(cache[(company, period)], company, period, scope, metric)
            if metric == "debt" and any(item.get("debt_definition") != debt_definition for item in selected):
                raise SourceError("ambiguous_debt_definition")
            for item in selected:
                evidence[item["id"]] = item
            return selected[0]

        for company in companies:
            if "revenue_growth" in ratios:
                prior, current = fact(company, periods[0], "revenue"), fact(company, periods[1], "revenue")
                checks.append({"operation": "growth_percent", "refs": [current["id"], prior["id"]],
                               "unit": "percent", "places": 2, "comparable_periods": True})
            for ratio in ratios:
                if ratio == "revenue_growth":
                    continue
                operation, metrics = RATIO_SPECS[ratio]
                target_periods = periods[-1:] if ratio in ("roe", "roa") else periods
                for period in target_periods:
                    numerator = fact(company, period, metrics[0])
                    if operation == "return_on_average":
                        opening, closing = fact(company, periods[-2], metrics[1]), fact(company, period, metrics[1])
                        checks.append({"operation": operation,
                                       "refs": [numerator["id"], opening["id"], closing["id"]],
                                       "unit": "percent", "places": 2, "average_balance_convention": True})
                    else:
                        denominator = fact(company, period, metrics[1])
                        checks.append({"operation": operation, "refs": [numerator["id"], denominator["id"]],
                                       "unit": "percent" if operation == "percent" else "ratio", "places": 2})
    except SourceError as error:
        code = str(error)
        status = "needs_review" if code.startswith(("rag_", "invalid_rag", "ambiguous_")) else "insufficient_evidence"
        return outcome(language, status, code)
    return generate(question, {"language": language, "evidence": list(evidence.values()), "checks": checks}, provider)


def revenue_growth(question, client, provider, *, language, company, scope, prior, current, comparable):
    """Backward-compatible SIAME revenue-growth entry point."""
    return financial_analysis(question, client, provider, language=language, companies=[company], scope=scope,
                              periods=[prior, current], ratios=["revenue_growth"], comparable=comparable)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", action="append", required=True, help="Issuer code; repeat for peers")
    parser.add_argument("--scope", required=True, choices=("standalone", "consolidated"))
    parser.add_argument("--period", action="append", help="ISO period end; repeat in chronological order")
    parser.add_argument("--prior", help="Legacy revenue-growth prior period")
    parser.add_argument("--current", help="Legacy revenue-growth current period")
    parser.add_argument("--ratio", action="append", choices=("revenue_growth", *RATIO_SPECS), default=None)
    parser.add_argument("--debt-definition")
    parser.add_argument("--comparable-periods", action="store_true",
                        help="Confirm compatible scope, duration, currency, units and definitions")
    parser.add_argument("--question", required=True)
    parser.add_argument("--language", default="en", choices=("en", "fr", "ar"))
    parser.add_argument("--local", action="store_true", help="Use local SQLite instead of RAG HTTP")
    parser.add_argument("--rag-url", default=os.getenv("BOURSAMIND_RAG_URL", "http://127.0.0.1:8001"))
    parser.add_argument("--ollama-url", default=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"))
    parser.add_argument("--model", default="qwen3.5:9b-q4_K_M")
    args = parser.parse_args()
    periods = args.period or ([args.prior, args.current] if args.prior and args.current else [])
    ratios = args.ratio or (["revenue_growth"] if args.prior and args.current else [])
    try:
        if args.local:
            from app.rag.local_client import LocalFinancialClient
            client = LocalFinancialClient(
                os.environ["FINANCIAL_DB_PATH"]
            )
        else:
            client = ObservationClient(
                args.rag_url,
                os.getenv("BOURSAMIND_RAG_TOKEN")
            )
        provider = ollama_provider(args.model, args.ollama_url, 120, 512)
        result = financial_analysis(args.question, client, provider, language=args.language,
                                    companies=[company.upper() for company in args.company], scope=args.scope,
                                    periods=periods, ratios=ratios, comparable=args.comparable_periods,
                                    debt_definition=args.debt_definition)
    except SourceError as error:
        result = outcome(args.language, "needs_review", str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
