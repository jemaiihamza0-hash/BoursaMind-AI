"""Read the pinned BVMT collection into versioned, local lake quarantine."""
import argparse
from collections import Counter
from contextlib import ExitStack, closing
import csv
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pymupdf

from .data_lake import Lake, digest
from .financial_extraction import EXACT, amount, clean, table_scale

VERSION = "bvmt-deep-1"
MONTHS = "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre".split()
ISIN = re.compile(r"TN[A-Z0-9]{9}[0-9]")


def document_date(text):
    match = re.search(r"\b(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche) (\d{1,2}) (\w+) (20\d\d)\b", clean(text))
    if match and match[2] in MONTHS:
        return date(int(match[3]), MONTHS.index(match[2])+1, int(match[1])).isoformat()


def explicit_date(text):
    match = re.search(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](20\d\d)(?!\d)", text)
    if match:
        try:
            return date(int(match[3]), int(match[2]), int(match[1])).isoformat()
        except ValueError:
            return None


def candidate(family, entity, metric, value, day=None, unit=None, **source):
    return dict(family=family, entity=entity, metric=metric, value=str(value),
                observation_date=day, unit=unit, publication_date=None,
                available_at=None, training_eligible=False, disposition="quarantine", **source)


def restore_index_cell(words, bbox):
    right = next((w for w in words if all(abs(a-b) < .1 for a, b in zip(w[:4], bbox))), None)
    if not right or not re.fullmatch(r"\d{3},\d{2}", right[4]):
        return None
    prefix = [w for w in words if abs(w[1]-right[1]) < 1
              and 0 <= right[0]-w[2] < 4 and re.fullmatch(r"\d{1,3}", w[4])]
    if len(prefix) == 1:
        return amount(prefix[0][4]+" "+right[4]), [prefix[0][:5], right[:5]]


def bulletin(words, day, page):
    for index in (word for word in words if word[4] in {"TUNINDEX", "TUNINDEX20"}):
        matches = [w for w in words if w[0] > index[2]+25 and abs(w[1]-index[1]) < 2
                   and re.fullmatch(r"[\d\s]+,\d{2}", w[4])]
        if len(matches) == 1 and amount(matches[0][4]) > 0:
            w = matches[0]
            repair = restore_index_cell(words, w[:4])
            value, raw = (repair[0], " ".join(word[4] for word in repair[1])) if repair else (amount(w[4]), w[4])
            bbox = (repair[1][0][0], *w[1:4]) if repair else w[:4]
            yield candidate("indices", index[4], "level", value, day,
                            "index_points", page=page, bbox=bbox, raw=raw)
    if not any(w[4] == "Ouverture" and 360 < w[0] < 390 for w in words):
        return
    if not any(clean(w[4]) == "cloture" and 490 < w[0] < 520 for w in words):
        return
    for marker in (w for w in words if w[0] < 65 and ISIN.fullmatch(w[4])):
        row = sorted((w for w in words if abs(w[1]-marker[1]) < 2), key=lambda w: w[0])
        prices = {}
        for metric, edge in zip(("open", "high", "low", "close"), (400, 464, 496, 528)):
            cells = [w for w in row if abs(w[2]-edge) < 7 and re.fullmatch(r"\d+,\d{3}", w[4])]
            if len(cells) == 1:
                value = amount(cells[0][4])
                if value > 0:
                    prices[metric] = (value, cells[0])
        values = {metric: item[0] for metric, item in prices.items()}
        if any(v > values.get("high", v) or v < values.get("low", v) for v in values.values()):
            continue
        for metric, (value, cell) in prices.items():
            yield candidate("equity", marker[4], metric, value, day, "TND_per_security",
                            page=page, bbox=cell[:4], table="cotation électronique",
                            raw=" ".join(w[4] for w in row))


def statement_columns(page, text, number, document_name, *, continuation_scale=None, extra_labels=None,
                      note_column=None):
    lines = [clean(line) for line in text.splitlines()]
    headings = [line for line in lines if line.startswith(("bilan", "etat de resultat", "etat de flux de tresorerie"))]
    scale = table_scale(clean(text)) or continuation_scale
    if not (headings or continuation_scale) or not scale:
        return
    scope = "unknown"
    if any("consolide" in heading.split() or "consolides" in heading.split() for heading in headings):
        scope = "consolidated"
    elif any("individuel" in heading.split() or "individuels" in heading.split() for heading in headings):
        scope = "standalone"
    words = sorted(page.get_text("words"), key=lambda word: (word[1], word[0]))
    rows = []
    for word in words:
        if not rows or word[1]-rows[-1][0][1] > 2:
            rows.append([])
        rows[-1].append(word)
    labels = EXACT | {"total actif": "assets", "total passif": "liabilities",
                      "total des produits d exploitation": "operating_revenue",
                      "flux nets de tresorerie lies aux activites d exploitation": "operating_cash_flow",
                      "flux nets de tresorerie lies aux activites d investissement": "investing_cash_flow",
                      "total des charges d exploitation": "operating_expenses"}
    labels.update(extra_labels or {})
    columns = []
    for row in rows:
        row.sort(key=lambda word: word[0])
        dates = [(word[0], day) for word in row if re.fullmatch(r"\d{2}/\d{2}/20\d{2}", word[4])
                 and (day := explicit_date(word[4]))]
        if len(dates) >= 2 and len({day for _, day in dates}) == len(dates):
            columns = dates
            continue
        if not columns:
            continue
        left_edge = columns[0][0]-20
        label = clean(" ".join(w[4] for w in row if w[2] < left_edge and not (
            note_column and note_column[0] <= w[0] <= note_column[1]
            and re.fullmatch(r"\d+(?:\.\d+)+", w[4]))))
        metric = labels.get(label)
        if metric not in set((extra_labels or {}).values()) | {"assets", "liabilities", "equity", "revenue", "net_income", "financial_debt",
                          "operating_revenue", "operating_cash_flow", "investing_cash_flow", "operating_expenses",
                          "current_assets", "noncurrent_assets", "current_liabilities", "noncurrent_liabilities",
                          "opening_cash", "closing_cash", "change_in_cash", "parent_income"}:
            continue
        for index, (left, day) in enumerate(columns):
            right = columns[index+1][0]-20 if index+1 < len(columns) else page.rect.width
            cells = [w for w in row if left-20 <= w[0] < right]
            raw = " ".join(w[4] for w in cells)
            value = amount(raw)
            if value is not None:
                yield candidate("financial_geometry", document_name, metric, value*scale,
                                day, "TND", page=number, raw=raw, label=label, scale=scale,
                                scope=scope, bbox=[cells[0][0], min(w[1] for w in cells),
                                                   cells[-1][2], max(w[3] for w in cells)],
                                identity_status="issuer_mapping_required")


def pdf_records(path, kind, diagnostics):
    with pymupdf.open(path) as doc:
        for page in doc:
            text = page.get_text()
            number = page.number+1
            if len(text.strip()) < 80 and page.get_images():
                diagnostics["ocr_pages"] += 1
            if kind == "official_bulletin":
                day = document_date(text)
                if day:
                    yield from bulletin(page.get_text("words"), day, number)
            if kind == "financial_statement":
                yield from statement_columns(page, text, number, path.name)
            if kind == "issuer_profile" and "Code ISIN" in text:
                fields = dict(zip(text.splitlines(), text.splitlines()[1:]))
                isin = re.sub(r"\s+", "", fields.get("Code ISIN", ""))
                if ISIN.fullmatch(isin):
                    for label in ("Dénomination sociale", "Secteur d'activité", "Marché de la Cote",
                                  "Compartiment", "Mode de cotation", "Introduction en Bourse"):
                        if fields.get(label):
                            yield candidate("securities", isin, clean(label), fields[label],
                                            page=number, raw=label+"\n"+fields[label])
            for line_no, line in enumerate(text.splitlines(), 1):
                if re.search(r"\b(TUNINDEX(?:20)?|capitalisation boursière|market cap(?:italization)?|dividende|dividend|split)\b", line, re.I):
                    yield candidate("document_evidence", path.name, "source_line", line.strip(),
                                    page=number, line=line_no, raw=line)


def workbook_records(path):
    with ZipFile(path) as archive:
        def xml(member):
            return ET.fromstring(archive.read(member))

        def string(element):
            return "".join(t.text or "" for t in element.findall(".//{*}t"))

        shared = [string(x) for x in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in archive.namelist() else []
        relations = {x.get("Id"): x.get("Target") for x in xml("xl/_rels/workbook.xml.rels")}
        book = xml("xl/workbook.xml")
        props = book.find("{*}workbookPr")
        epoch = date(1904, 1, 1) if props is not None and props.get("date1904") in {"1", "true"} else date(1899, 12, 30)
        for sheet in book.findall(".//{*}sheet"):
            target = relations[next(value for key, value in sheet.attrib.items() if key.endswith("}id"))]
            member = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/"+target)
            name_col, dates, latest, category = None, {}, set(), None
            sheet_xml = xml(member)
            merges = {m.get("ref").split(":")[0]: m.get("ref").split(":")[-1]
                      for m in sheet_xml.findall(".//{*}mergeCell")}
            date_cells = {}
            for row in sheet_xml.findall(".//{*}row"):
                cells = {}
                for cell in row.findall("{*}c"):
                    ref = cell.get("r")
                    value = cell.findtext("{*}v")
                    kind = cell.get("t")
                    if kind == "s":
                        value = shared[int(value)]
                    elif kind == "inlineStr":
                        value = string(cell)
                    if value:
                        cells[re.match(r"[A-Z]+", ref)[0]] = (ref, value, kind, cell.find("{*}f"))
                for col, (header_ref, value, _, _) in cells.items():
                    label = clean(value)
                    if label == "denomination":
                        name_col = col
                        dates, latest = {}, set()
                        date_cells = {}
                    if label.startswith(("vl au ", "derniere vl", "vl anterieure")):
                        end_col = re.match(r"[A-Z]+", merges.get(header_ref, header_ref))[0]
                        for mapped in {col, end_col}:
                            dates[mapped] = explicit_date(value)
                            latest.add(mapped)
                            if dates[mapped]:
                                date_cells[mapped] = header_ref
                    if label.startswith(("opcvm de ", "sicav obligataires", "fcp obligataires")):
                        category = value.strip()
                # An explicit date in a valuation-header column may be stored as an Excel serial.
                if name_col not in cells:
                    for col in sorted(latest & cells.keys()):
                        _, value, kind, _ = cells[col]
                        if kind in (None, "n") and value.isdigit() and 35000 < int(value) < 60000:
                            dates[col] = (epoch + timedelta(days=int(value))).isoformat()
                            date_cells[col] = cells[col][0]
                        elif day := explicit_date(value):
                            dates[col] = day
                            date_cells[col] = cells[col][0]
                    continue
                fund_cell = cells[name_col]
                if name_col == "A" and fund_cell[1].isdigit() and "B" in cells:
                    # In the merged A:B denomination header, A contains the row number.
                    fund_cell = cells["B"]
                fund = fund_cell[1].strip()
                if clean(fund) == "denomination":
                    continue
                if fund_cell[2] not in {"s", "inlineStr", "str"} or not any(c.isalpha() for c in fund):
                    continue
                for col in sorted(latest & cells.keys()):
                    ref, value, kind, formula = cells[col]
                    if kind in (None, "n") and re.fullmatch(r"\d+(?:\.\d+)?", value) and Decimal(value) > 0:
                        yield candidate("fund_nav", fund, "nav_per_unit", Decimal(value), dates[col],
                                        sheet=sheet.get("name"), cell=ref, fund_cell=fund_cell[0],
                                        date_cell=date_cells.get(col),
                                        manager=cells.get("C", (None, None))[1] if name_col == "A" else None,
                                        raw=value, category=category,
                                        formula_present=formula is not None,
                                        formula=None if formula is None else formula.text)


def overview_indicators(lines):
    text = [" ".join(w["text"].strip() for w in line) for line in lines]
    days = {day for line in text
            if re.search(r"trading session of|s[ée]ance du", line, re.I)
            and (day := explicit_date(line))}
    if len(days) != 1:
        return
    day = days.pop()
    en_number = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
    for index, line in enumerate(text):
        if match := re.match(rf"Capitalization \(MD\) ({en_number})(?=\s|$)", line, re.I):
            yield candidate("market_statistics", "BVMT", "capitalization", Decimal(match[1].replace(",", "")),
                            day, "million_TND", page=2, line=index+1, raw=line)
        if match := re.fullmatch(rf"Main Market ({en_number}) ({en_number}) ({en_number}) ({en_number}) ({en_number}) ({en_number})", line):
            for metric, value, unit in zip(("trades", "volume", "turnover"), match.groups()[3:],
                                           ("transactions", "securities", "TND")):
                yield candidate("market_statistics", "BVMT Main Market", metric,
                                Decimal(value.replace(",", "")), day, unit,
                                page=2, line=index+1, raw=line)
        if index+1 >= len(text) or not re.search(r"TUNINDEX Daily Change .* TUNINDEX20 Daily Change", line):
            continue
        number = en_number + r"\.\d{2}"
        match = re.fullmatch(rf"({number}) -?\d+\.\d+% {number} {number} ({number}) -?\d+\.\d+% {number} {number}", text[index+1])
        if match:
            for name, value in zip(("TUNINDEX", "TUNINDEX20"), match.groups()):
                yield candidate("indices", name, "level", Decimal(value.replace(",", "")),
                                day, "index_points", page=2, line=index+2,
                                raw=text[index+1], table="Market Indicators & Activity")


def capital_workbook_records(path):
    import xlrd

    book = xlrd.open_workbook(path, on_demand=True)
    try:
        for sheet in book.sheets():
            labels = {}
            for index in range(sheet.nrows):
                cells = sheet.row(index)
                values = [cell.value for cell in cells]
                headers = {clean(value): c for c, value in enumerate(values) if isinstance(value, str) and value}
                if {"societes", "nature de l operation"} <= headers.keys():
                    labels = headers
                    continue
                if not labels:
                    continue
                company = values[labels["societes"]]
                operation = values[labels["nature de l operation"]]
                if not isinstance(company, str) or not company.strip() or not isinstance(operation, str) or not operation.strip():
                    continue
                for label, column in labels.items():
                    cell = cells[column]
                    value = cell.value
                    if value in ("", "-") or label == "societes":
                        continue
                    unit = "TND" if label.endswith(" en d") else None
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode).date().isoformat()
                    elif cell.ctype == xlrd.XL_CELL_NUMBER:
                        value = Decimal(str(value))
                    elif cell.ctype != xlrd.XL_CELL_TEXT:
                        continue
                    yield candidate("capital_issuance", company.strip(), label, value, unit=unit,
                                    sheet=sheet.name, row=index+1, column=column+1,
                                    raw=str(cell.value), operation=operation.strip())
    finally:
        book.release_resources()


def extract_overview_ocr(db, source, lake_root, entries):
    from .financial_ocr import LocalOCR

    reader = LocalOCR(Path(__file__).resolve().parents[1] / "tessdata", lake_root / "bvmt_ocr_cache")
    for entry in entries:
        overview_layout = (entry["document_type"] == "market_overview"
                           or (entry["document_type"] == "official_bulletin"
                               and "physionomie-seance" in entry["filename"].lower()))
        if not overview_layout or entry["exact_duplicate_of"]:
            continue
        path, checksum = entry["relative_path"], entry["sha256"]
        raw, = db.execute("SELECT diagnostics FROM bvmt_deep_files WHERE version=? AND path=?",
                          (VERSION, path)).fetchone()
        diagnostics = json.loads(raw)
        if diagnostics.get("overview_ocr_revision") == 2:
            continue
        try:
            with pymupdf.open(source / path) as document:
                records = list(overview_indicators(reader.read(document[1], checksum)[0]))
            diagnostics["overview_ocr"] = "recognized" if records else "unsupported_page_2_layout"
        except Exception as exc:
            records = []
            diagnostics["overview_ocr"] = f"error: {exc}"
        with db:
            db.execute("DELETE FROM bvmt_deep_candidates WHERE version=? AND path=? AND ordinal>=?",
                       (VERSION, path, 1_000_000))
            diagnostics["overview_ocr_revision"] = 2
            for index, row in enumerate(records, 1_000_000):
                row.update(source_path=path, source_sha256=checksum, document_type=entry["document_type"],
                           document_layout="market_overview",
                           extraction_method="tesseract_tsv", licensing_status="unknown")
                db.execute("INSERT INTO bvmt_deep_candidates VALUES (?,?,?,?)",
                           (VERSION, path, index, json.dumps(row, ensure_ascii=False)))
            diagnostics["observations"] = db.execute(
                "SELECT count(*) FROM bvmt_deep_candidates WHERE version=? AND path=?",
                (VERSION, path)).fetchone()[0]
            db.execute("UPDATE bvmt_deep_files SET diagnostics=? WHERE version=? AND path=?",
                       (json.dumps(diagnostics), VERSION, path))


def run(source, lake_root, evaluation, *, overview_ocr=False):
    manifest = evaluation / "BVMT_SOURCE_MANIFEST.csv"
    manifest_hash = digest(manifest)
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        entries = list(csv.DictReader(stream))
    paths = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
    if paths != {entry["relative_path"] for entry in entries}:
        raise ValueError("Source tree differs from pinned inventory")
    lake = Lake(lake_root)
    finance = lake.root.parent / "processed" / "financial.db"
    financial_before = digest(finance)
    with closing(lake.connect()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS bvmt_deep_files (
            version TEXT, path TEXT, hash TEXT, kind TEXT, status TEXT, diagnostics TEXT,
            PRIMARY KEY(version,path));
        CREATE TABLE IF NOT EXISTS bvmt_deep_candidates (
            version TEXT, path TEXT, ordinal INTEGER, payload TEXT,
            PRIMARY KEY(version,path,ordinal));
        """)
        for entry in entries:
            rel, checksum, kind, ext = (entry[k] for k in ("relative_path","sha256","document_type","extension"))
            path = source / rel
            if digest(path) != checksum:
                raise ValueError(f"Pinned source changed: {rel}")
            previous = db.execute("SELECT diagnostics,status FROM bvmt_deep_files WHERE version=? AND path=? AND hash=?",
                                  (VERSION, rel, checksum)).fetchone()
            if previous and previous[1] != "unsupported_legacy_xls":
                details = json.loads(previous[0])
                if ((ext != "xlsx" or details.get("merged_name_header"))
                        and (kind != "financial_statement" or details.get("statement_columns"))):
                    continue
            diag = {"ocr_pages": 0, "observations": 0}
            if ext == "xlsx":
                diag["merged_name_header"] = True
            if kind == "financial_statement":
                diag["statement_columns"] = True
            status = "parsed"
            with db:
                if entry["exact_duplicate_of"]:
                    status = "duplicate"
                    records = ()
                elif ext == "pdf":
                    records = pdf_records(path, kind, diag)
                elif ext == "xlsx":
                    records = workbook_records(path)
                elif ext == "xls":
                    records = capital_workbook_records(path)
                else:
                    status = "prior_csv_pipeline" if ext == "csv" else "unsupported_legacy_xls"
                    records = ()
                db.execute("DELETE FROM bvmt_deep_candidates WHERE version=? AND path=?", (VERSION, rel))
                try:
                    for i, row in enumerate(records):
                        row.update(source_sha256=checksum, source_path=rel, document_type=kind,
                                   filename_date_hint=explicit_date(path.stem),
                                   extraction_method={"pdf": "pdf_native", "xlsx": "xlsx_xml",
                                                      "xls": "xls_biff"}[ext],
                                   licensing_status="unknown")
                        db.execute("INSERT INTO bvmt_deep_candidates VALUES (?,?,?,?)",
                                   (VERSION, rel, i, json.dumps(row,ensure_ascii=False)))
                        diag["observations"] += 1
                except Exception as exc:
                    status = "parse_error"
                    diag["error"] = str(exc)
                    db.execute("DELETE FROM bvmt_deep_candidates WHERE version=? AND path=?", (VERSION, rel))
                    diag["observations"] = 0
                db.execute("INSERT OR REPLACE INTO bvmt_deep_files VALUES (?,?,?,?,?,?)",
                           (VERSION, rel, checksum, kind, status, json.dumps(diag)))
        if overview_ocr:
            extract_overview_ocr(db, source, lake.root, entries)
        if financial_before != digest(finance) or manifest_hash != digest(manifest):
            raise ValueError("Baseline changed during extraction")
        for entry in entries:
            if digest(source / entry["relative_path"]) != entry["sha256"]:
                raise ValueError(f"Source changed during extraction: {entry['relative_path']}")
        reports(db, evaluation, manifest_hash, financial_before)


def reports(db, evaluation, manifest_hash, financial_hash):
    output = evaluation / "datasets" / VERSION
    output.mkdir(parents=True, exist_ok=True)
    categories, families, dates, securities = {}, Counter(), [], {}
    unknown_dates, equity_fields, methods = Counter(), Counter(), Counter()
    equity_keys = set()
    with (output / "files.jsonl").open("w", encoding="utf-8") as stream:
        for path, checksum, kind, status, info in db.execute(
                "SELECT path,hash,kind,status,diagnostics FROM bvmt_deep_files WHERE version=?", (VERSION,)):
            info = json.loads(info)
            stats = categories.setdefault(kind, Counter())
            stats.update({"discovered": 1, status: 1, "with_records": bool(info["observations"]),
                          "records": info["observations"], "ocr_pages": info["ocr_pages"]})
            if ocr_status := info.get("overview_ocr"):
                stats["overview_ocr_attempted"] += 1
                stats["overview_ocr_recognized"] += ocr_status == "recognized"
            stream.write(json.dumps(dict(path=path,sha256=checksum,kind=kind,status=status,**info))+"\n")
    with ExitStack() as files:
        stream = files.enter_context((output / "candidates.jsonl").open("w", encoding="utf-8"))
        by_family = {}
        for payload, in db.execute("SELECT payload FROM bvmt_deep_candidates WHERE version=?", (VERSION,)):
            stream.write(payload+"\n")
            row = json.loads(payload)
            family = row["family"]
            if family not in by_family:
                by_family[family] = files.enter_context((output / f"{family}.jsonl").open("w", encoding="utf-8"))
            by_family[family].write(payload+"\n")
            families[row["family"]] += 1
            methods[row["extraction_method"]] += 1
            if row["observation_date"] is None:
                unknown_dates[row["family"]] += 1
            if row["family"] == "equity":
                securities.setdefault(row["entity"], set()).add(row["observation_date"])
                dates.append(row["observation_date"])
                equity_keys.add((row["entity"], row["observation_date"], row["metric"]))
    for _, _, metric in equity_keys:
        equity_fields[metric] += 1
    db.execute("""CREATE TEMP VIEW reconciliation AS SELECT
        json_extract(payload,'$.family') family, json_extract(payload,'$.entity') entity,
        json_extract(payload,'$.metric') metric, json_extract(payload,'$.observation_date') day,
        json_extract(payload,'$.unit') unit, json_extract(payload,'$.scope') scope,
        payload FROM bvmt_deep_candidates
        WHERE version='bvmt-deep-1'""")
    conflicts = 0
    agreements = 0
    db.create_function("canonical_decimal", 1, lambda value: str(Decimal(value).normalize()),
                       deterministic=True)
    with (output / "reconciliation.jsonl").open("w", encoding="utf-8") as stream:
        for family, entity, metric, day, unit, scope, values, payloads in db.execute("""
            SELECT family,entity,metric,day,unit,scope,
                count(DISTINCT CASE WHEN family IN ('equity','indices','fund_nav','financial_geometry','market_statistics')
                    THEN canonical_decimal(json_extract(payload,'$.value'))
                    ELSE json_extract(payload,'$.value') END),json_group_array(json(payload))
            FROM reconciliation WHERE day IS NOT NULL
            GROUP BY family,entity,metric,day,unit,scope HAVING count(*)>1"""):
            conflicts += values > 1
            agreements += values == 1
            stream.write(json.dumps(dict(family=family,entity=entity,metric=metric,date=day,
                                         unit=unit,scope=scope,
                                         conflicting=values>1,sources=json.loads(payloads)))+"\n")
    summary = dict(categories=categories, families=families, equity_securities=len(securities),
                   equity_sessions_by_isin={isin: len(days) for isin, days in securities.items()},
                   equity_session_keys=sum(len(days) for days in securities.values()),
                   equity_metric_key_counts=equity_fields, extraction_methods=methods,
                   missing_observation_dates=unknown_dates,
                   equity_start=min(dates,default=None), equity_end=max(dates,default=None),
                   conflicts=conflicts, repeated_agreements=agreements,
                   source_hashes_verified=sum(x["discovered"] for x in categories.values()),
                   manifest_sha256=manifest_hash, financial_db_sha256=financial_hash,
                   lake_integrity=db.execute("PRAGMA integrity_check").fetchone()[0],
                   production_admitted=0, training_eligible=0)
    (output / "summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--lake", type=Path, default=Path("data/lake"))
    parser.add_argument("--evaluation", type=Path, default=Path("evaluation"))
    parser.add_argument("--overview-ocr", action="store_true")
    args = parser.parse_args()
    run(args.source, args.lake, args.evaluation, overview_ocr=args.overview_ocr)
