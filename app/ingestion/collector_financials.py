"""Bank indicators derived from the Collector corpus (Financial Engine input).

`build` reads published Collector documents of known banks (read-only catalog, corpus under the
store lock with a fresh view), parses their financial statements and writes every printed figure
it located to `<root>/collector_financials.sqlite`, rebuilt atomically. The historical
`financial.db` is never written. Queries pick, for each issuer, metric, period and scope, the
best-supported figure (VERIFIED before EXTRACTED, financial statements before annual reports)
and report disagreements between sources instead of hiding them.
"""

import argparse
import json
import os
import re
import sqlite3
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

from app.rag_backend.bank_statements import RATIOS, fold, ratios, statement_observations
from app.rag_backend.issuers import ISSUERS, display_name, document_issuer, sector

CORPUS = "collector-corpus"
STATEMENTS = re.compile(r"ef[dc]\d{6}|etats?[-_ %20]*financiers|financial[-_ ]statements", re.I)
REPORTS = re.compile(r"rapport[-_ %20]*annuel|annual[-_ ]report", re.I)
METRICS = ("total_assets", "total_liabilities", "equity", "minority_interests", "loans", "deposits",
           "banking_income", "banking_expenses", "pnb", "cost_of_risk", "staff_costs", "general_expenses",
           "depreciation", "operating_income", "net_income", "net_income_group")
SCHEMA = """CREATE TABLE observations(
    issuer TEXT, metric TEXT, statement TEXT, scope TEXT, period TEXT, value TEXT, printed INTEGER,
    scale INTEGER, currency TEXT, status TEXT, page INTEGER, raw TEXT, note TEXT, kind TEXT,
    document TEXT, version TEXT, sha256 TEXT, source TEXT, title TEXT);
CREATE INDEX observations_lookup ON observations(issuer, period, scope, metric);
CREATE TABLE documents(document TEXT, version TEXT, issuer TEXT, kind TEXT, source TEXT,
    pages INTEGER, observations INTEGER, checks TEXT);
CREATE TABLE build(built_at TEXT DEFAULT CURRENT_TIMESTAMP, documents INTEGER, observations INTEGER);"""


def document_kind(meta):
    name = unquote(urlsplit(meta.get("url") or "").path.rsplit("/", 1)[-1]) + " " + (meta.get("title") or "")
    if STATEMENTS.search(name):
        return "statements"
    if REPORTS.search(name):
        return "annual_report"
    return None


def declared_scope(meta):
    """Scope stated by the document name (efd/efc, individuels/consolidés), or None."""
    name = fold(unquote(urlsplit(meta.get("url") or "").path.rsplit("/", 1)[-1]) + " " + (meta.get("title") or ""))
    if re.search(r"efc\d{6}|consolid", name):
        return "consolidated"
    if re.search(r"efd\d{6}|individuel", name):
        return "standalone"
    return None


def page_texts(corpus, content):
    """Pages of one published content, rebuilt from its overlapping chunks."""
    data = corpus.get(where={"content": content}, include=["documents", "metadatas"])
    items = sorted(zip(data["ids"], data["documents"], data["metadatas"]),
                   key=lambda item: int(item[0].split(":", 1)[1].split("-", 1)[0]))
    pages = {}
    for _, text, meta in items:
        page = meta.get("page")
        current = pages.get(page)
        if current is None:
            pages[page] = text
            continue
        tail = current[-700:]
        start = tail.find(text[:60])
        pages[page] = current[:len(current) - len(tail) + start] + text if start >= 0 else current + "\n" + text
    return sorted(((page or 0, text) for page, text in pages.items()), key=lambda item: item[0])


def read_pages(vectors, content):
    """Pages of one content under the store lock. A reader can meet an index the worker has just
    rewritten (Chroma "Error loading hnsw index"): it retries once with a fresh view."""
    from chromadb.errors import InternalError

    from app.vector_store import open_persistent_client, store_lock

    for attempt in (1, 2):
        with store_lock(vectors):
            try:
                return page_texts(open_persistent_client(vectors, fresh=True).get_collection(CORPUS), content)
            except InternalError:
                if attempt == 2:
                    raise


def bank_documents(catalog):
    db = sqlite3.connect(f"file:{Path(catalog).as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        rows = db.execute("""SELECT collection, metadata FROM collector_documents
            WHERE status='published'""").fetchall()
    finally:
        db.close()
    for content, payload in rows:
        meta = json.loads(payload)
        issuer, kind = document_issuer(meta), document_kind(meta)
        if issuer and sector(issuer) == "bank" and kind:
            yield content, meta, issuer, kind


def build(root, issuers=None):
    root = Path(root)
    target = root / "collector_financials.sqlite"
    temporary = target.with_suffix(".building")
    temporary.unlink(missing_ok=True)
    out = sqlite3.connect(temporary)
    out.executescript(SCHEMA)
    total_docs = total_obs = 0
    for content, meta, issuer, kind in bank_documents(root / "ingestion_catalog.sqlite"):
        if issuers and issuer not in issuers:
            continue
        pages = read_pages(root / "vectors", content)
        candidates = [(page, text) for page, text in pages
                      if re.search(r"bilan|resultat|total (des )?actifs|produit net bancaire", fold(text))]
        observations, checks = statement_observations(candidates)
        scope = declared_scope(meta)
        for item in observations:
            out.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                issuer, item["metric"], item["statement"], scope or item["scope"], item["period"],
                item["value"], item["printed"], item["scale"], item["currency"], item["status"],
                item["page"], item["raw"], item["note"], kind, meta["id"], meta["version_id"], meta["sha256"],
                meta["url"], meta.get("title")))
        out.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?)", (
            meta["id"], meta["version_id"], issuer, kind, meta["url"], len(pages), len(observations),
            json.dumps(checks, default=str)))
        total_docs += 1
        total_obs += len(observations)
    out.execute("INSERT INTO build(documents, observations) VALUES (?,?)", (total_docs, total_obs))
    out.commit()
    out.close()
    os.replace(temporary, target)
    return {"documents": total_docs, "observations": total_obs, "database": str(target)}


class BankFinancials:
    """Read-only queries over the derived observations."""

    def __init__(self, database):
        self.database = Path(database)

    def connect(self):
        if not self.database.exists():
            raise FileNotFoundError("collector_financials.sqlite has not been built")
        db = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def selected(self, issuer, scope):
        """{(metric, period): observation} with the best-supported figure per key, and conflicts."""
        with self.connect() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM observations WHERE issuer=? AND scope=?", (issuer, scope))]
        rank = lambda row: (row["status"] == "VERIFIED", row["kind"] == "statements", row["version"] or "")
        best, conflicts = {}, []
        for row in sorted(rows, key=rank, reverse=True):
            key = (row["metric"], row["period"])
            if key not in best:
                best[key] = row
            elif (Decimal(row["value"]) != Decimal(best[key]["value"]) and row["status"] == "VERIFIED"
                  and best[key]["status"] == "VERIFIED"):
                conflicts.append({"metric": key[0], "period": key[1], "kept": best[key]["value"],
                                  "other": row["value"], "other_source": row["source"]})
        return best, conflicts

    def profile(self, issuer, period=None, scope="standalone"):
        """Metrics and computable ratios for one bank and year-end (latest available by default)."""
        best, conflicts = self.selected(issuer, scope)
        periods = sorted({key[1] for key in best}, reverse=True)
        if not periods:
            return {"issuer": issuer, "name": display_name(issuer), "scope": scope, "status": "no_data"}
        period = period or periods[0]
        if len(period) == 4:
            period = next((p for p in periods if p.startswith(period)), f"{period}-12-31")
        prior = next((p for p in periods if p < period), None)
        metrics = {metric: self._public(best[(metric, period)])
                   for metric in METRICS if (metric, period) in best}
        if not metrics:
            return {"issuer": issuer, "name": display_name(issuer), "scope": scope, "period": period,
                    "status": "no_data", "available_periods": periods}
        # Ratios use cross-checked figures only.
        values = {key: (Decimal(row["value"]), row["status"]) for key, row in best.items()
                  if row["status"] == "VERIFIED"}
        return {"issuer": issuer, "name": display_name(issuer), "scope": scope, "period": period,
                "prior_period": prior, "currency": "TND", "unit": "TND (values converted from the printed unit)",
                "status": "ok", "metrics": metrics,
                "prior_metrics": {metric: self._public(best[(metric, prior)])
                                  for metric in METRICS if prior and (metric, prior) in best},
                "ratios": {name: {**ratio, "value": float(ratio["value"])}
                           for name, ratio in ratios(values, period, prior).items()},
                "conflicts": [c for c in conflicts if c["period"] in (period, prior)],
                "available_periods": periods}

    def compare(self, issuers, period, scope="standalone"):
        """Side-by-side profiles; only banks with figures for the same year-end, scope and currency."""
        profiles = [self.profile(code, period, scope) for code in issuers]
        compatible = [p for p in profiles if p["status"] == "ok"]
        periods = {p["period"] for p in compatible}
        excluded = [{"issuer": p["issuer"], "reason": p["status"]} for p in profiles if p["status"] != "ok"]
        if len(periods) > 1:
            reference = max(periods)
            excluded += [{"issuer": p["issuer"], "reason": f"period {p['period']} != {reference}"}
                         for p in compatible if p["period"] != reference]
            compatible = [p for p in compatible if p["period"] == reference]
        shared = [metric for metric in METRICS if all(metric in p["metrics"] for p in compatible)]
        shared_ratios = [name for name in list(RATIOS) + ["pnb_growth_pct", "net_income_growth_pct"]
                         if all(name in p["ratios"] for p in compatible)]
        return {"period": next(iter(periods), period), "scope": scope, "currency": "TND",
                "banks": compatible, "excluded": excluded, "comparable_metrics": shared,
                "comparable_ratios": shared_ratios,
                "rankings": {name: sorted(((p["issuer"], p["ratios"][name]["value"]) for p in compatible),
                                          key=lambda item: item[1], reverse=True)
                             for name in shared_ratios}}

    def coverage(self):
        with self.connect() as db:
            rows = db.execute("""SELECT issuer, scope, period, COUNT(*) n,
                SUM(status='VERIFIED') verified FROM observations GROUP BY issuer, scope, period""").fetchall()
            documents = db.execute("SELECT issuer, kind, COUNT(*) FROM documents GROUP BY issuer, kind").fetchall()
            built = db.execute("SELECT built_at, documents, observations FROM build").fetchone()
        coverage = {code: {"name": display_name(code), "documents": {}, "periods": []}
                    for code, spec in ISSUERS.items() if spec[0] == "bank"}
        for issuer, kind, count in documents:
            coverage[issuer]["documents"][kind] = count
        for row in rows:
            coverage[row["issuer"]]["periods"].append(
                {"scope": row["scope"], "period": row["period"], "observations": row["n"],
                 "verified": row["verified"]})
        return {"built_at": built[0] if built else None, "banks": coverage}

    @staticmethod
    def _public(row):
        return {"value": float(Decimal(row["value"])), "printed": row["printed"], "scale": row["scale"],
                "status": row["status"], "page": row["page"], "source": row["source"],
                "document": row["document"], "version": row["version"], "kind": row["kind"]}


def main():
    from app.config import COLLECTOR_ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["build", "profile", "compare", "coverage"])
    parser.add_argument("--root", type=Path, default=COLLECTOR_ROOT)
    parser.add_argument("--issuer", action="append")
    parser.add_argument("--period")
    parser.add_argument("--scope", default="standalone", choices=["standalone", "consolidated"])
    args = parser.parse_args()
    store = BankFinancials(args.root / "collector_financials.sqlite")
    if args.operation == "build":
        result = build(args.root, set(args.issuer) if args.issuer else None)
    elif args.operation == "profile":
        result = [store.profile(code, args.period, args.scope) for code in args.issuer or []]
    elif args.operation == "compare":
        result = store.compare(args.issuer or [], args.period, args.scope)
    else:
        result = store.coverage()
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
