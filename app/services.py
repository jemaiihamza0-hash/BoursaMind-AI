"""Shared read-only services of the API: the synchronised corpus, the financial store and the
annual-report analysis that combines them. Routes stay thin; the logic lives here and in
app.engine / app.retrieval."""
from functools import lru_cache

import httpx

from app.config import COLLECTOR_ROOT
from app.engine.store import Financials
from app.issuers import ISSUERS, display_name
from app.retrieval.corpus import CollectorCorpus, grounded_answer

FINANCIALS = COLLECTOR_ROOT / "collector_financials.sqlite"


@lru_cache(maxsize=1)
def corpus() -> CollectorCorpus:
    return CollectorCorpus()


def financials() -> Financials:
    return Financials(FINANCIALS)


class UnknownIssuer(LookupError):
    pass


def issuer_code(code: str) -> str:
    """A registered issuer, or an unregistered one known by its statements' file-name stem."""
    code = code.strip().upper()
    if code in ISSUERS:
        return code
    try:
        if financials().sector_of(code) != "unknown":
            return code
    except FileNotFoundError:
        pass
    raise UnknownIssuer(code)


HIGHLIGHTS = (("activity", "faits marquants et évolution de l'activité"),
              ("strategy", "stratégie et perspectives"),
              ("risk", "gestion des risques, créances classées et provisions"))


async def analyze_report(code: str, year: int, scope: str, offload):
    """Figures (engine), peer position (sector distribution) and documentary highlights, with
    a narrative restricted to the cited passages. `offload` runs blocking calls off the loop."""
    store, reader = financials(), corpus()
    profile = await offload(store.profile, code, str(year), scope)
    peers = None
    if profile["status"] == "ok":
        analysis = await offload(store.sector_analysis, profile["sector"], profile["period"], scope)
        peers = {name: {"value": profile["ratios"][name]["value"], "sector_median": spread["median"],
                        "q1": spread["q1"], "q3": spread["q3"], "peers": spread["count"],
                        "rank": next(i for i, (who, _) in enumerate(spread["ranking"], 1) if who == code),
                        "status": profile["ratios"][name]["status"]}
                 for name, spread in analysis.get("ratios", {}).items()
                 if name in profile["ratios"] and spread["count"] >= 3
                 and any(who == code for who, _ in spread["ranking"])}
    highlights = {}
    for theme, question in HIGHLIGHTS:
        highlights[theme] = await offload(reader.search, f"{display_name(code)} {year} {question}", 3,
                                          [code], {year}, True)
    passages = list({hit["chunk_sha256"]: hit for hits in highlights.values() for hit in hits}.values())
    narrative = None
    if passages:
        try:
            narrative = await grounded_answer(
                f"Résume, à partir des extraits, les faits marquants de l'activité, la stratégie et la gestion "
                f"des risques de {display_name(code)} en {year}.", passages, [code])
        except (TimeoutError, httpx.HTTPError):
            narrative = {"status": "model_unavailable"}
    return {"issuer": code, "name": display_name(code), "year": year, "scope": scope,
            "financials": profile, "peer_position": peers, "highlights": highlights, "narrative": narrative,
            "method": "Figures: printed statements, VERIFIED when accounting identities hold; ratios use "
                      "VERIFIED figures only. Narrative: local model restricted to the cited passages; "
                      "numbers absent from them void the narrative."}
