"""Financial figures derived from the Collector corpus (Financial Engine input), every sector.

`build` reads the published Collector documents that are financial statements or annual reports
(read-only catalog, corpus through a warm read view under the store lock), parses their
statements with the sector profile they carry (bank, insurance, leasing, company) and writes to
`<root>/collector_financials.sqlite`, rebuilt atomically:

- observations: recognised concepts (total assets, net income, premiums...), VERIFIED when the
  accounting identities hold, EXTRACTED otherwise;
- line_items: every printed statement line, recognised or not, so that no figure is dropped;
- documents: what each document gave (pages, profile, closing date, identity checks).

The historical `financial.db` is never written. Queries pick, for each issuer, metric, period and
scope, the best-supported figure (VERIFIED first, then statements before annual reports, then the
document closing on that period, then the latest version), count the documents that print the
same value (corroboration) and report every disagreement instead of hiding it.
"""

import argparse
import json
import os
import re
import sqlite3
import statistics
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

from app.engine.statements import (GROWTH, PROFILES, RATIOS, declared_unit, fold, ratios,
                                   statement_observations)
from app.issuers import ISSUERS, display_name, document_issuer, sector, statement_stem

CORPUS = "collector-corpus"
STATEMENTS = re.compile(r"ef[dcis][-_]?\d{6}|etats?[-_ %20]*financiers|financial[-_ ]statements", re.I)
REPORTS = re.compile(r"rapport[-_ %20]*annuel|annual[-_ ]report", re.I)
STATEMENT_PAGE = re.compile(r"bilan|resultat|total (des )?actifs|etat de|flux de tresorerie|produit net bancaire"
                            r"|الموازن|النتائج|التدفقات|مجموع")
METRICS = tuple(dict.fromkeys(metric for profile in PROFILES.values() for metric in profile["concepts"]))
SCHEMA = """CREATE TABLE observations(
    issuer TEXT, sector TEXT, profile TEXT, metric TEXT, statement TEXT, scope TEXT, period TEXT,
    period_source TEXT, value TEXT, printed TEXT, scale INTEGER, currency TEXT, status TEXT, page INTEGER,
    raw TEXT, note TEXT, kind TEXT, closing TEXT, document TEXT, version TEXT, sha256 TEXT, source TEXT,
    title TEXT);
CREATE INDEX observations_lookup ON observations(issuer, scope, period, metric);
CREATE INDEX observations_sector ON observations(sector, period, metric);
CREATE TABLE line_items(
    issuer TEXT, sector TEXT, scope TEXT, period TEXT, page INTEGER, label TEXT, code TEXT, value TEXT,
    printed TEXT, scale INTEGER, metric TEXT, raw TEXT, document TEXT, version TEXT, source TEXT);
CREATE INDEX line_items_lookup ON line_items(issuer, scope, period);
CREATE TABLE documents(document TEXT, version TEXT, issuer TEXT, registered INTEGER, sector TEXT,
    profile TEXT, kind TEXT, scope TEXT, closing TEXT, source TEXT, title TEXT, pages INTEGER,
    statement_pages INTEGER, observations INTEGER, verified INTEGER, line_items INTEGER, checks TEXT);
CREATE TABLE build(built_at TEXT DEFAULT CURRENT_TIMESTAMP, documents INTEGER, observations INTEGER,
    line_items INTEGER, skipped INTEGER);"""


def _file_name(meta):
    return unquote(urlsplit(meta.get("url") or "").path.rsplit("/", 1)[-1])


def document_kind(meta):
    name = _file_name(meta) + " " + (meta.get("title") or "")
    if STATEMENTS.search(name):
        return "statements"
    if REPORTS.search(name):
        return "annual_report"
    return None


def declared_scope(meta):
    """Scope stated by the document name (efd/efc, individuels/consolidés), or None."""
    name = fold(_file_name(meta) + " " + (meta.get("title") or ""))
    if re.search(r"efc[-_]?\d{6}|consolid", name):
        return "consolidated"
    if re.search(r"efd[-_]?\d{6}|individuel", name):
        return "standalone"
    return None


def declared_closing(meta):
    """Closing date stated by the file name ("efd311225", "...-31-12-2024"), or None."""
    name = _file_name(meta).lower()
    match = re.search(r"ef[dcis][-_]?(\d{2})(\d{2})(\d{2}(?:\d{2})?)(?!\d)", name)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3)[-2:]) + 2000
    else:
        match = re.search(r"(?<!\d)(\d{2})[-_.](\d{2})[-_.](20\d{2})(?!\d)", name)
        if not match:
            return None
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        return date(year, month, day)
    except ValueError:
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


def read_pages(reader, content):
    """Pages of one content under the store lock, from a warm read view (StoreReader). A reader
    can meet an index the worker has just rewritten (Chroma "Error loading hnsw index"): it
    retries once with a reopened view."""
    from chromadb.errors import InternalError

    from app.retrieval.vector_store import store_lock

    for attempt in (1, 2):
        with store_lock(reader.path):
            try:
                return page_texts(reader.client().get_collection(CORPUS), content)
            except InternalError:
                reader.reset()
                if attempt == 2:
                    raise


def financial_documents(catalog):
    """(content, metadata, issuer, kind) of every published statement or annual report, and the
    number of such documents no issuer could be attributed to. The catalog is read in one
    statement and closed at once: the worker writes to it."""
    db = sqlite3.connect(f"file:{Path(catalog).as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        rows = db.execute("SELECT collection, metadata FROM collector_documents WHERE status='published'").fetchall()
    finally:
        db.close()
    found, skipped = [], 0
    for content, payload in rows:
        meta = json.loads(payload)
        kind = document_kind(meta)
        if not kind:
            continue
        issuer = document_issuer(meta) or (statement_stem(meta) if kind == "statements" else None)
        if issuer:
            found.append((content, meta, issuer, kind))
        else:
            skipped += 1
    return found, skipped


def build(root, issuers=None):
    root = Path(root)
    target = root / "collector_financials.sqlite"
    temporary = target.with_suffix(".building")
    temporary.unlink(missing_ok=True)
    out = sqlite3.connect(temporary)
    out.executescript(SCHEMA)
    totals = {"documents": 0, "observations": 0, "line_items": 0}
    from app.retrieval.vector_store import StoreReader

    reader = StoreReader(root / "vectors")
    documents, skipped = financial_documents(root / "ingestion_catalog.sqlite")
    for content, meta, issuer, kind in documents:
        if issuers and issuer not in issuers:
            continue
        pages = read_pages(reader, content)
        candidates = [(page, text) for page, text in pages if STATEMENT_PAGE.search(fold(text))]
        closing, scope = declared_closing(meta), declared_scope(meta)
        lines = []
        observations, checks = statement_observations(candidates, closing, line_items=lines,
                                                      document_unit=declared_unit(pages))
        profile = (observations or lines or [{"profile": None}])[0]["profile"]
        issuer_sector = sector(issuer) if issuer in ISSUERS else (profile or "unknown")
        identity = (kind, closing.isoformat() if closing else None, meta["id"], meta["version_id"],
                    meta["sha256"], meta["url"], meta.get("title"))
        for item in observations:
            out.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                issuer, issuer_sector, item["profile"], item["metric"], item["statement"], scope or item["scope"],
                item["period"], item["period_source"], item["value"], str(item["printed"]), item["scale"],
                item["currency"], item["status"], item["page"], item["raw"], item["note"], *identity))
        out.executemany("INSERT INTO line_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [(
            issuer, issuer_sector, scope or line["scope"], line["period"], line["page"], line["label"], line["code"],
            line["value"], str(line["printed"]), line["scale"], line["metric"], line["raw"], meta["id"],
            meta["version_id"], meta["url"]) for line in lines])
        out.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            meta["id"], meta["version_id"], issuer, issuer in ISSUERS, issuer_sector, profile, kind, scope,
            identity[1], meta["url"], meta.get("title"), len(pages), len(candidates), len(observations),
            sum(item["status"] == "VERIFIED" for item in observations), len(lines), json.dumps(checks, default=str)))
        totals["documents"] += 1
        totals["observations"] += len(observations)
        totals["line_items"] += len(lines)
    out.execute("INSERT INTO build(documents, observations, line_items, skipped) VALUES (?,?,?,?)",
                (totals["documents"], totals["observations"], totals["line_items"], skipped))
    out.commit()
    out.close()
    os.replace(temporary, target)
    return totals | {"unattributed": skipped, "database": str(target)}


def _year_period(periods, period):
    """A year ("2024") means that year's latest closing among the available periods."""
    if period and len(period) == 4:
        return next((p for p in periods if p.startswith(period)), f"{period}-12-31")
    return period or (periods[0] if periods else None)


def _prior(periods, period):
    """The same closing one year earlier (a half-year is never compared with a year-end)."""
    target = f"{int(period[:4]) - 1}{period[4:]}"
    return target if target in periods else None


class Financials:
    """Read-only queries over the derived observations and statement lines."""

    def __init__(self, database):
        self.database = Path(database)

    def connect(self):
        if not self.database.exists():
            raise FileNotFoundError("collector_financials.sqlite has not been built")
        db = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def _rows(self, sql, args=()):
        db = self.connect()
        try:
            return [dict(row) for row in db.execute(sql, args).fetchall()]
        finally:
            db.close()

    def selected(self, issuer, scope):
        """{(metric, period): observation} with the best-supported figure per key, and the
        disagreements: 'conflict' when two VERIFIED figures differ, 'discrepancy' otherwise. A
        figure contradicted by a verified figure of a document of the same kind (statements against
        statements) is marked `contested` and stays out of the ratios; a management report's summary
        does not outweigh the audited statements, but the conflict is reported."""
        rows = self._rows("SELECT * FROM observations WHERE issuer=? AND scope=?", (issuer, scope))
        rank = lambda row: (row["status"] == "VERIFIED", row["kind"] == "statements",
                            row["closing"] == row["period"], row["version"] or "")
        best, agreeing, disagreements = {}, {}, []
        for row in sorted(rows, key=rank, reverse=True):
            key = (row["metric"], row["period"])
            if key not in best:
                best[key], agreeing[key] = row, {row["document"]}
            elif Decimal(row["value"]) == Decimal(best[key]["value"]):
                agreeing[key].add(row["document"])
            elif row["document"] != best[key]["document"]:
                conflict = row["status"] == best[key]["status"] == "VERIFIED"
                best[key]["contested"] = best[key].get("contested") or (conflict and row["kind"] == best[key]["kind"])
                disagreements.append({
                    "metric": key[0], "period": key[1], "kept": best[key]["value"], "kept_status": best[key]["status"],
                    "kept_source": best[key]["source"], "other": row["value"], "other_status": row["status"],
                    "other_source": row["source"],
                    "severity": "conflict" if conflict else "discrepancy"})
        for key, row in best.items():
            row["corroborated_by"] = len(agreeing[key])
            row.setdefault("contested", False)
        return best, disagreements

    def scopes(self, issuer):
        return [row["scope"] for row in self._rows(
            "SELECT DISTINCT scope FROM observations WHERE issuer=? ORDER BY scope DESC", (issuer,))]

    def profile(self, issuer, period=None, scope="standalone"):
        """Metrics and ratios of one issuer for one closing (latest available by default)."""
        best, disagreements = self.selected(issuer, scope)
        periods = sorted({key[1] for key in best}, reverse=True)
        head = {"issuer": issuer, "name": display_name(issuer), "sector": self.sector_of(issuer), "scope": scope}
        if not periods:
            return head | {"status": "no_data", "available_scopes": self.scopes(issuer)}
        period = _year_period(periods, period)
        prior = _prior(periods, period)
        metrics = {metric: self._public(best[(metric, period)]) for metric in METRICS if (metric, period) in best}
        if not metrics:
            return head | {"period": period, "status": "no_data", "available_periods": periods}
        # Ratios use cross-checked, uncontested figures only.
        values = {key: (Decimal(row["value"]), row["status"]) for key, row in best.items()
                  if row["status"] == "VERIFIED" and not row["contested"]}
        return head | {
            "period": period, "prior_period": prior, "currency": "TND",
            "unit": "TND (values converted from the printed unit)", "status": "ok", "metrics": metrics,
            "prior_metrics": {metric: self._public(best[(metric, prior)])
                              for metric in METRICS if prior and (metric, prior) in best},
            "ratios": {name: {**ratio, "value": float(ratio["value"])}
                       for name, ratio in ratios(values, period, prior).items()},
            "inconsistencies": [d for d in disagreements if d["period"] in (period, prior)],
            "available_periods": periods}

    def history(self, issuer, scope="standalone", metrics=None):
        """Every period of each metric, with the change against the same closing one year earlier."""
        best, disagreements = self.selected(issuer, scope)
        series = {}
        for (metric, period), row in sorted(best.items(), key=lambda item: item[0][1]):
            if metrics and metric not in metrics:
                continue
            points = series.setdefault(metric, [])
            value = Decimal(row["value"])
            change = None
            previous = next((point for point in points if point["period"] == _prior([point["period"]], period)), None)
            if previous and previous["value"] > 0:
                change = round(float((value / Decimal(str(previous["value"])) - 1) * 100), 2)
            points.append({"period": period, "value": float(value), "status": row["status"],
                           "contested": row["contested"],
                           "change_pct": change, "corroborated_by": row["corroborated_by"], "source": row["source"],
                           "page": row["page"]})
        return {"issuer": issuer, "name": display_name(issuer), "scope": scope, "currency": "TND",
                "series": series, "inconsistencies": disagreements}

    def compare(self, issuers, period, scope="standalone"):
        """Side-by-side profiles; only issuers with figures for the same closing, scope and currency."""
        profiles = [self.profile(code, period, scope) for code in issuers]
        compatible = [p for p in profiles if p["status"] == "ok"]
        periods = {p["period"] for p in compatible}
        excluded = [{"issuer": p["issuer"], "reason": p["status"]} for p in profiles if p["status"] != "ok"]
        if len(periods) > 1:
            reference = max(periods, key=lambda value: (sum(p["period"] == value for p in compatible), value))
            excluded += [{"issuer": p["issuer"], "reason": f"period {p['period']} != {reference}"}
                         for p in compatible if p["period"] != reference]
            compatible = [p for p in compatible if p["period"] == reference]
        shared = [metric for metric in METRICS if compatible and all(metric in p["metrics"] for p in compatible)]
        names = list(RATIOS) + [f"{metric}_growth_pct" for metric in GROWTH]
        shared_ratios = [name for name in names if compatible and all(name in p["ratios"] for p in compatible)]
        return {"period": next(iter({p["period"] for p in compatible}), period), "scope": scope, "currency": "TND",
                "issuers": compatible, "excluded": excluded, "comparable_metrics": shared,
                "comparable_ratios": shared_ratios,
                "rankings": {name: sorted(((p["issuer"], p["ratios"][name]["value"]) for p in compatible),
                                          key=lambda item: item[1], reverse=True)
                             for name in shared_ratios}}

    def sector_of(self, issuer):
        if issuer in ISSUERS:
            return sector(issuer)
        rows = self._rows("SELECT sector FROM documents WHERE issuer=? LIMIT 1", (issuer,))
        return rows[0]["sector"] if rows else "unknown"

    def sector_issuers(self, name):
        return [row["issuer"] for row in self._rows(
            "SELECT DISTINCT issuer FROM documents WHERE sector=? ORDER BY issuer", (name,))]

    def sector_analysis(self, name, period, scope="standalone"):
        """Distribution (median, quartiles, min, max) of each ratio and metric over the issuers of a
        sector that publish the same closing, with each issuer's figures and its rank."""
        members = self.sector_issuers(name)
        if not members:
            return {"sector": name, "status": "no_data"}
        comparison = self.compare(members, period, scope)

        def distribution(values):
            values = sorted(values)
            quartiles = statistics.quantiles(values, n=4) if len(values) >= 4 else None
            return {"count": len(values), "median": round(statistics.median(values), 2), "min": values[0],
                    "max": values[-1], "q1": round(quartiles[0], 2) if quartiles else None,
                    "q3": round(quartiles[2], 2) if quartiles else None}

        indicators = {}
        for ratio in sorted({r for p in comparison["issuers"] for r in p["ratios"]}):
            values = [(p["issuer"], p["ratios"][ratio]["value"]) for p in comparison["issuers"] if ratio in p["ratios"]]
            if len(values) >= 2:
                indicators[ratio] = distribution([v for _, v in values]) | {
                    "ranking": sorted(values, key=lambda item: item[1], reverse=True)}
        totals = {}
        for metric in METRICS:
            values = [(p["issuer"], p["metrics"][metric]["value"]) for p in comparison["issuers"]
                      if metric in p["metrics"] and p["metrics"][metric]["status"] == "VERIFIED"]
            if len(values) >= 2:
                totals[metric] = distribution([v for _, v in values]) | {
                    "sum": sum(v for _, v in values),
                    "ranking": sorted(values, key=lambda item: item[1], reverse=True)}
        return {"sector": name, "period": comparison["period"], "scope": scope, "currency": "TND",
                "status": "ok" if comparison["issuers"] else "no_data", "members": members,
                "covered": [p["issuer"] for p in comparison["issuers"]], "excluded": comparison["excluded"],
                "ratios": indicators, "metrics": totals,
                "method": "Ratios from VERIFIED figures only; distributions over issuers closing on the same date."}

    def statements(self, issuer, period=None, scope="standalone"):
        """Every printed statement line of one closing (recognised concepts and the others)."""
        rows = self._rows("""SELECT period, page, label, code, value, printed, scale, metric, raw, document, source
            FROM line_items WHERE issuer=? AND scope=? ORDER BY period DESC, document, page, rowid""",
                          (issuer, scope))
        periods = sorted({row["period"] for row in rows}, reverse=True)
        period = _year_period(periods, period)
        lines = [row for row in rows if row["period"] == period]
        documents = {}
        for row in lines:
            documents.setdefault(row["document"], {"document": row["document"], "source": row["source"], "lines": []})
            documents[row["document"]]["lines"].append(
                {key: row[key] for key in ("page", "label", "code", "value", "printed", "scale", "metric")})
        return {"issuer": issuer, "name": display_name(issuer), "scope": scope, "period": period,
                "available_periods": periods, "currency": "TND", "documents": list(documents.values()),
                "line_count": len(lines), "status": "ok" if lines else "no_data"}

    def search_lines(self, text, issuer=None, period=None, sector_name=None, limit=50):
        """Statement lines whose label contains every word of `text` (accents and case ignored)."""
        words = fold(text).split()
        if not words:
            return []
        sql = "SELECT * FROM line_items WHERE " + " AND ".join("label LIKE ?" for _ in words)
        args = [f"%{word}%" for word in words]
        for column, value in (("issuer", issuer), ("sector", sector_name)):
            if value:
                sql += f" AND {column}=?"
                args.append(value)
        if period:
            sql += " AND period LIKE ?"
            args.append(f"{period}%")
        sql += " ORDER BY period DESC LIMIT ?"
        args.append(limit)
        return [{key: row[key] for key in ("issuer", "sector", "scope", "period", "label", "code", "value", "printed",
                                          "scale", "metric", "page", "source")} for row in self._rows(sql, args)]

    def inconsistencies(self, issuer=None, severity=None):
        """Disagreements between documents and failed accounting identities across the store."""
        codes = [issuer] if issuer else [row["issuer"] for row in self._rows(
            "SELECT DISTINCT issuer FROM observations ORDER BY issuer")]
        found = []
        for code in codes:
            for scope in self.scopes(code):
                found += [{"issuer": code, "scope": scope, **d} for d in self.selected(code, scope)[1]
                          if not severity or d["severity"] == severity]
        failed = []
        for row in self._rows("SELECT issuer, source, checks FROM documents" + (" WHERE issuer=?" if issuer else ""),
                              (issuer,) if issuer else ()):
            failed += [{"issuer": row["issuer"], "source": row["source"], "page": check["page"],
                        "identity": check["identity"], "difference": check.get("difference")}
                       for check in json.loads(row["checks"]) if not check["holds"]]
        return {"disagreements": found, "failed_identities": failed}

    def coverage(self):
        documents = self._rows("""SELECT sector, issuer, kind, COUNT(*) n, SUM(observations) observations,
            SUM(verified) verified, SUM(line_items) lines FROM documents GROUP BY sector, issuer, kind""")
        periods = self._rows("""SELECT issuer, scope, period, COUNT(*) n, SUM(status='VERIFIED') verified
            FROM observations GROUP BY issuer, scope, period""")
        built = self._rows("SELECT * FROM build")
        sectors = {}
        for row in documents:
            entry = sectors.setdefault(row["sector"], {"issuers": {}, "documents": 0, "observations": 0,
                                                       "verified": 0, "line_items": 0})
            issuer = entry["issuers"].setdefault(row["issuer"], {"name": display_name(row["issuer"]),
                                                                 "registered": row["issuer"] in ISSUERS,
                                                                 "documents": {}, "periods": []})
            issuer["documents"][row["kind"]] = row["n"]
            entry["documents"] += row["n"]
            entry["observations"] += row["observations"] or 0
            entry["verified"] += row["verified"] or 0
            entry["line_items"] += row["lines"] or 0
        where = {code: entry["issuers"][code] for entry in sectors.values() for code in entry["issuers"]}
        for row in periods:
            if row["issuer"] in where:
                where[row["issuer"]]["periods"].append({"scope": row["scope"], "period": row["period"],
                                                        "observations": row["n"], "verified": row["verified"]})
        return {"built_at": built[0]["built_at"] if built else None, "build": built[0] if built else None,
                "sectors": sectors}

    @staticmethod
    def _public(row):
        return {"value": float(Decimal(row["value"])), "value_exact": row["value"], "printed": int(row["printed"]),
                "scale": row["scale"],
                "status": row["status"], "statement": row["statement"], "page": row["page"], "raw": row["raw"],
                "period_source": row["period_source"], "corroborated_by": row.get("corroborated_by", 1),
                "contested": row.get("contested", False),
                "source": row["source"], "document": row["document"], "version": row["version"], "kind": row["kind"]}


def main():
    from app.config import COLLECTOR_ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["build", "profile", "history", "compare", "sector", "coverage",
                                              "inconsistencies"])
    parser.add_argument("--root", type=Path, default=COLLECTOR_ROOT)
    parser.add_argument("--issuer", action="append")
    parser.add_argument("--sector")
    parser.add_argument("--period")
    parser.add_argument("--scope", default="standalone", choices=["standalone", "consolidated"])
    args = parser.parse_args()
    store = Financials(args.root / "collector_financials.sqlite")
    if args.operation == "build":
        result = build(args.root, set(args.issuer) if args.issuer else None)
    elif args.operation == "profile":
        result = [store.profile(code, args.period, args.scope) for code in args.issuer or []]
    elif args.operation == "history":
        result = [store.history(code, args.scope) for code in args.issuer or []]
    elif args.operation == "compare":
        result = store.compare(args.issuer or [], args.period, args.scope)
    elif args.operation == "sector":
        result = store.sector_analysis(args.sector, args.period, args.scope)
    elif args.operation == "inconsistencies":
        result = store.inconsistencies((args.issuer or [None])[0])
    else:
        result = store.coverage()
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
