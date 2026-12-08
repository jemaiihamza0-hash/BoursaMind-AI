"""Plan or append native PDF evidence for one historical filing and year."""
import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

import pymupdf

from .financial_evidence import Cell, reconcile
from .financial_evidence_store import append_evidence
from .financial_extraction import MAX_BYTES, MAX_PAGES, PDF_LOCK, amount, clean, period, rows_from_table, table_scale
from .financial_models import ExtractRequest, Extraction
from .financial_review import encoded, source_pdf
from .financial_review_auth import ReviewDenied, authenticate, load_policy
from .financial_validation import POSITIVE_EXPENSE_OPERATING_IDENTITY

METHOD = "pymupdf_native_v1"
TARGETS = {"net_income", "operating_income"}
FOREIGN_CURRENCY = re.compile(r"\b(?:eur|usd|gbp|euros?|dollars?)\b")


def cash_flow_input(page, table, issuer, filename, digest, scope, scope_page, year):
    """Recover a single aligned result row inside a merged cash-flow table."""
    rows = table.extract()
    if not rows or clean(rows[0][0] or "") != "designations":
        return
    context = page.get_text(clip=pymupdf.Rect(0, 0, page.rect.width, table.bbox[1]))
    title = clean(context)
    scale = table_scale(title)
    if not scale or "etat de flux de tresorerie" not in title or FOREIGN_CURRENCY.search(title):
        return
    headers = [(i, period(raw.strip()), raw) for i, raw in enumerate(rows[0][1:], 1) if raw]
    if len(headers) != 2 or any(end is None for _, end, _ in headers) or headers[0][1] == headers[1][1]:
        return
    labels = page.search_for("Résultat de l'exercice", clip=pymupdf.Rect(table.bbox))
    if len(labels) != 1:
        return
    label = labels[0]
    if clean(page.get_textbox(label)) != "resultat de l exercice":
        return
    for i, end, raw_header in headers:
        header_box = table.rows[0].cells[i]
        if end.year != year or header_box is None or label.y0 <= header_box[3] or label.x1 >= header_box[0]:
            continue
        words = page.get_text("words", clip=pymupdf.Rect(header_box[0], label.y0-2, header_box[2], label.y1+2))
        if not words or any(abs((w[1]+w[3]-label.y0-label.y1)/2) > 2 for w in words):
            continue
        raw = " ".join(w[4] for w in sorted(words))
        value = amount(raw)
        if value is None:
            continue
        box = (min(w[0] for w in words), min(w[1] for w in words),
               max(w[2] for w in words), max(w[3] for w in words))
        yield Cell(issuer, filename, digest, page.number+1, "cash_flow", scope, str(end), "",
                   "cash_flow_net_income_input", page.get_textbox(label).strip(), None, raw,
                   value * scale, "TND", scale, box, tuple(label), tuple(header_box), raw_header,
                   context, scope_page, None, METHOD, extraction_version=METHOD, method=METHOD,
                   status="REVIEW_REQUIRED")


def native_cells(data, digest, issuer, filename, year):
    if len(data) > MAX_BYTES or sha256(data).hexdigest() != digest:
        raise ReviewDenied("Native PDF does not match the selected SHA-256")
    request = ExtractRequest(document_id=filename, company=issuer, company_name=issuer)
    cells = []
    scope, scope_page = "unknown", 0
    with PDF_LOCK, pymupdf.open(stream=data, filetype="pdf") as pdf:
        if pdf.needs_pass or not 0 < len(pdf) <= MAX_PAGES:
            raise ReviewDenied("Encrypted PDF or page limit exceeded")
        for page in pdf:
            page_text = page.get_text()
            headings = {clean(line) for line in page_text.splitlines()}
            scopes = {kind for kind, titles in (
                ("standalone", {"etats financiers individuels"}),
                ("consolidated", {"etats financiers consolides", "partie iii etats financiers consolides"}),
            ) if titles & headings}
            if page.number == 0:
                scopes.update(kind for kind, label in (("standalone", "individuels"),
                                                       ("consolidated", "consolides"))
                              if re.search(r"\betats financiers " + label + r" arretes au\b", clean(page_text)))
            if len(scopes) > 1 or "partie iv" in headings:
                scope, scope_page = "unknown", 0
            elif scopes:
                scope, scope_page = scopes.pop(), page.number + 1
            for table in page.find_tables().tables:
                evidence = []
                rows_from_table(page, table, request, digest, scope, evidence=evidence)
                if not evidence and scope != "unknown":
                    cells.extend(cash_flow_input(page, table, issuer, filename, digest, scope, scope_page, year))
                for row, label_box, header_box, header, context in evidence:
                    if (row.period.year != year or row.scope != scope or scope == "unknown"
                            or row.statement not in {"income_statement", "cash_flow"}
                            or not row.scale or row.currency != "TND" or row.unit != "money"
                            or FOREIGN_CURRENCY.search(clean(context))
                            or not row.value.is_finite() or not row.label or not clean(header)):
                        continue
                    boxes = (row.source.bbox, label_box, header_box)
                    if any(box is None or pymupdf.Rect(box).is_empty
                           or not page.rect.contains(pymupdf.Rect(box)) for box in boxes):
                        continue
                    cells.append(Cell(
                        issuer, filename, digest, row.source.page, row.statement, scope,
                        str(row.period), "", row.metric, row.label, None, row.source.raw_cell,
                        row.value, row.currency, row.scale, *map(tuple, boxes), header, context,
                        scope_page, None, METHOD, extraction_version=METHOD, method=METHOD,
                        status="REVIEW_REQUIRED",
                    ))
    return cells


def plan(data, snapshot, year):
    cells = native_cells(data, snapshot.document_hash, snapshot.company, snapshot.document_id, year)
    historical = {(row.metric, row.scope, str(row.period), row.statement, row.currency, row.scale,
                   row.value, row.label, row.source.page, row.source.bbox, row.source.raw_cell)
                  for row in snapshot.observations if row.status == "REVIEW_REQUIRED"
                  and row.source.document_hash == snapshot.document_hash}
    targets = [cell for cell in cells if cell.metric in TARGETS and cell.statement == "income_statement"
               and (cell.metric, cell.scope, cell.period, cell.statement, cell.currency, cell.scale,
                    cell.value, cell.label, cell.page, cell.bbox, cell.raw) in historical]
    groups = defaultdict(list)
    for cell in cells:
        groups[cell.scope, cell.period].append(cell)
    selected, checks, diagnostics = {}, [], []
    for target in targets:
        rules = ({"net_income_cash_flow_input"} if target.scope == "standalone" else {"group_income_allocation"}
                 ) if target.metric == "net_income" else (
                     {"standalone_operating_income", POSITIVE_EXPENSE_OPERATING_IDENTITY[0]}
                     if target.scope == "standalone" else {"consolidated_operating_income"})
        members = groups[target.scope, target.period]
        outcomes = [check for check in reconcile(members) if check["rule"] in rules]
        passed = [check for check in outcomes if check["result"] == "passed"
                  and target.evidence_id in check["evidence"]]
        diagnostics.append(dict(metric=target.metric, period=target.period, scope=target.scope,
                                page=target.page, value=target.value, eligible=len(passed) == 1,
                                checks=outcomes))
        if len(passed) == 1:
            check = passed[0]
            checks.append(check | {"version": METHOD})
            selected.update((cell.evidence_id, cell) for cell in members
                            if cell.evidence_id in check["evidence"])
    return list(selected.values()), checks, diagnostics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--year", type=int, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    path = args.database.resolve()
    issuer = args.issuer.upper()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT payload FROM financial_documents WHERE digest=? AND company=?",
                         (args.digest, issuer)).fetchone()
    if not row:
        parser.error("No snapshot matches the selected issuer and digest")
    snapshot = Extraction.model_validate_json(row[0])
    if (snapshot.document_hash, snapshot.company) != (args.digest, issuer):
        parser.error("Snapshot identity mismatch")
    if args.apply:
        policy = load_policy()
        authenticate(policy, {"administrator"})
        grant = policy["documents"].get(args.digest)
        if (Path(policy["database"]).resolve() != path or not grant
                or Path(grant["path"]).resolve() != args.pdf.resolve()):
            parser.error("Database or PDF differs from the authorized registry")
        data = source_pdf(policy, args.digest, issuer)
    else:
        with args.pdf.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    cells, checks, diagnostics = plan(data, snapshot, args.year)
    if args.apply and cells:
        append_evidence(path, cells, checks, [])
    print(encoded(dict(dry_run=args.dry_run, digest=args.digest, issuer=issuer, year=args.year,
                       evidence_cells=len(cells), passing_checks=len(checks), targets=diagnostics)))


if __name__ == "__main__":
    main()
