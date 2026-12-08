"""Trusted local operator entry point for the existing review workflow."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

import pymupdf

from .financial_gold import (build_gold, build_review_dataset, point_in_time_gold,
                             verify_release, write_release)
from .financial_review import CELL_KINDS, approval_controls, approved_evidence, bundle, decide, encoded, review_state
from .financial_review_auth import ReviewDenied, authenticate, load_policy, validate_windows_policy

HEX = re.compile(r"[a-f0-9]{64}")
REQUEST = re.compile(r"[a-zA-Z0-9_-]{16,80}")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("inspect", "decide"):
        cmd = commands.add_parser(name)
        cmd.add_argument("digest")
        cmd.add_argument("candidate")
        if name == "inspect":
            cmd.add_argument("--render-dir", type=Path)
        else:
            cmd.add_argument("--decision", choices=("approve", "reject", "needs_correction", "defer"), required=True)
            cmd.add_argument("--rationale", required=True)
            cmd.add_argument("--request-id", required=True)
            cmd.add_argument("--previous-revision")
            cmd.add_argument("--confirm", action="append", default=[])
    gold = commands.add_parser("export")
    gold.add_argument("--output", type=Path, required=True)
    gold.add_argument("--point-in-time", action="store_true")
    features = commands.add_parser("export-fundamentals")
    features.add_argument("--output", type=Path, required=True)
    for split in ("train", "validation", "test"):
        features.add_argument(f"--{split}-end", required=True)
    review_export = commands.add_parser("export-review")
    review_export.add_argument("--state", choices=("pending", "rejected"), required=True)
    review_export.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser("verify-release")
    verify.add_argument("dataset", type=Path)
    verify.add_argument("manifest", type=Path)
    queue = commands.add_parser("scaling-queue")
    queue.add_argument("--issuer")
    assist = commands.add_parser("assist", help="Inspect and explicitly confirm pending financial evidence")
    assist.add_argument("--issuer", default="")
    assist.add_argument("--year", type=int)
    audit = commands.add_parser("audit-summary")
    audit.add_argument("--output", type=Path, required=True)
    template = commands.add_parser("windows-policy-template")
    template.add_argument("--database", type=Path, required=True)
    template.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("validate-windows-policy")
    check.add_argument("policy", type=Path)
    return cli


def assist_review(database, policy, principal, *, issuer="", year=None):
    from .financial_review_api import _queue

    if principal.role != "reviewer" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ReviewDenied("Assisted review requires an authorized reviewer and an interactive terminal")
    offset = 0
    while True:
        page, more = _queue(database, 50, offset, "PENDING_REVIEW", issuer)
        rows = [row for row in page if row["document_sha256"] in policy["documents"]
                and policy["documents"][row["document_sha256"]]["issuer"] == row["issuer_id"]
                and (year is None or row["reporting_period"][:4] == str(year))]
        for index, row in enumerate(rows, 1):
            print(f'{index}. {row["issuer_id"]} {row["reporting_period"]} {row["scope"]} '
                  f'{row["metric"]} = {row["exact_value"]} {row["currency"]}, page {row["physical_page"]}')
        if not rows:
            if more:
                offset += 50
                continue
            print("Aucune autre observation en attente.")
            return
        choice = input("Numéro à examiner, Entrée pour quitter, S pour la page suivante : ").strip()
        if not choice:
            return
        if choice == "S" and more:
            offset += 50
            continue
        if choice not in {str(i) for i in range(1, len(rows) + 1)}:
            print("Choix invalide.")
            continue
        row = rows[int(choice) - 1]
        digest, candidate_id = row["document_sha256"], row["candidate_id"]
        packet, data = bundle(database, digest, candidate_id, policy)
        print(json.dumps({"pdf": policy["documents"][digest]["path"], **packet},
                         ensure_ascii=False, indent=2))
        try:
            if review_state(packet["decision_history"]) != "PENDING_REVIEW":
                raise ReviewDenied("Une décision existe déjà pour cette observation.")
            _, required = approval_controls(packet)
            approved_evidence(packet, data, required)
            print("Intégrité vérifiée. Inspectez les cellules dans le PDF indiqué.")
            confirmed = []
            for event in packet["source_cells"]:
                key = event["evidence_id"]
                if key not in required:
                    continue
                cell = event["payload"]
                prompt = f'Page {cell["page"]}, {cell["label"]}, {cell["raw"]} [{key}] : saisir CONFIRMER : '
                if input(prompt).strip() != "CONFIRMER":
                    break
                confirmed.append(key)
            if set(confirmed) != required:
                print("Validation annulée.")
                continue
            rationale = input("Justification de la décision : ").strip()
            if input(f"Saisir APPROUVER pour enregistrer la décision sur {candidate_id} : ").strip() != "APPROUVER":
                print("Validation annulée.")
                continue
            current_policy = load_policy()
            current_principal = authenticate(current_policy, {"reviewer"})
            if current_policy != policy or current_principal != principal:
                raise ReviewDenied("La politique ou le réviseur a changé. Relancez la revue.")
            result = decide(database, policy=current_policy, principal=current_principal, digest=digest,
                            candidate_id=candidate_id, decision="approve", rationale=rationale,
                            request_id=uuid4().hex, confirmed=confirmed)
            print(encoded(result))
        except ReviewDenied as exc:
            print(str(exc), file=sys.stderr)


def main():
    args = parser().parse_args()
    try:
        if args.command == "windows-policy-template":
            template = validate_windows_policy(dict(mode="windows-local", database=str(args.database),
                                                    roles={}, documents={}))
            with args.output.open("x", encoding="utf8") as stream:
                stream.write(json.dumps(template, indent=2) + "\n")
            return 0
        if args.command == "validate-windows-policy":
            policy = validate_windows_policy(json.loads(args.policy.read_text(encoding="utf-8-sig")))
            if not Path(policy["database"]).is_file():
                raise ReviewDenied("Policy database does not exist")
            from .financial_review import source_pdf
            for digest, source in policy["documents"].items():
                source_pdf(policy, digest, source["issuer"])
            from .financial_scaling_review import packages
            print(encoded(dict(valid=True, roles=len(policy["roles"]), documents=len(policy["documents"]),
                               diagnostic_packages=len(packages(policy)))))
            return 0
        policy = load_policy()
        roles = {"reviewer", "administrator"} if args.command == "inspect" else (
            {"reviewer"} if args.command in {"assist", "decide", "scaling-queue"} else {"administrator"})
        principal = authenticate(policy, roles)
        database = Path(policy["database"])
        if not database.is_file():
            raise ReviewDenied("Local finance database does not exist")
        if args.command == "assist":
            assist_review(database, policy, principal, issuer=args.issuer, year=args.year)
            return 0
        if args.command == "scaling-queue":
            from .financial_scaling_review import packages
            rows = [packet for packet in packages(policy) if not args.issuer or
                    packet["candidate"]["payload"]["issuer"] == args.issuer]
            print(encoded({"items": rows}))
            return 0
        if args.command == "audit-summary":
            counts = Counter()
            with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                for table in ("financial_review_decisions", "financial_review_deferrals"):
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(table,)).fetchone():
                        continue
                    for (payload,) in db.execute(f"SELECT payload FROM {table}"):
                        event=json.loads(payload)
                        if event["digest"] in policy["documents"]:
                            counts[event["decision"]] += 1
            with args.output.open("x",encoding="utf8") as stream:
                stream.write(encoded({"decision_counts": dict(counts)})+"\n")
            return 0
        if args.command == "verify-release":
            if not verify_release(args.dataset, args.manifest):
                raise ReviewDenied("Gold release integrity verification failed")
            print(encoded({"verified": True}))
            return 0
        if args.command == "export-review":
            result = build_review_dataset(database, args.state)
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded(result) + "\n")
            print(encoded({"version": result["version"], "facts": len(result["facts"]),
                           "state": args.state}))
            return 0
        if args.command == "export-fundamentals":
            from .lake_analytics import fundamental_export

            dataset = build_gold(database, policy, principal)
            result = fundamental_export(dataset, policy, args.train_end, args.validation_end,
                                        args.test_end)
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded(result) + "\n")
            print(encoded({"sha256": result["sha256"], "rows": len(result["rows"])}))
            return 0
        if args.command == "export":
            result = build_gold(database, policy, principal)
            if args.point_in_time:
                result = point_in_time_gold(result)
            manifest = write_release(result, args.output)
            print(encoded({"version": result["version"], "facts": len(result["facts"]),
                           "sha256": manifest["sha256"]}))
            return 0
        if not all(HEX.fullmatch(value) for value in (args.digest, args.candidate)):
            raise ReviewDenied("Document and candidate IDs must be SHA-256 identifiers")
        if args.command == "inspect":
            result, pdf_data = bundle(database, args.digest, args.candidate, policy)
            if result["candidate"]["kind"] not in CELL_KINDS and principal.role != "reviewer":
                raise ReviewDenied("Scaling packages require reviewer access")
            if args.render_dir:
                args.render_dir.mkdir(parents=True, exist_ok=True)
                pages = {event["payload"]["page"] for group in ("source_cells", "corroboration")
                         for event in result[group]}
                candidate = result["candidate"]["payload"]
                pages.add(candidate["page"])
                with pymupdf.open(stream=pdf_data, filetype="pdf") as document:
                    for page in sorted(pages):
                        with (args.render_dir / f"page-{page}.png").open("xb") as stream:
                            stream.write(document[page - 1].get_pixmap(dpi=150).tobytes("png"))
                    if candidate.get("bbox"):
                        with (args.render_dir / "candidate-cell.png").open("xb") as stream:
                            stream.write(document[candidate["page"]-1].get_pixmap(
                                dpi=220, clip=pymupdf.Rect(candidate["bbox"])).tobytes("png"))
        else:
            if (not REQUEST.fullmatch(args.request_id) or
                    not all(HEX.fullmatch(item) for item in [*args.confirm] +
                            ([args.previous_revision] if args.previous_revision else []))):
                raise ReviewDenied("Invalid request or revision identifier")
            result = decide(database, policy=policy, principal=principal, digest=args.digest,
                            candidate_id=args.candidate, decision=args.decision, rationale=args.rationale,
                            request_id=args.request_id, expected_revision=args.previous_revision,
                            confirmed=args.confirm)
        print(encoded(result))
        return 0
    except (EOFError, KeyboardInterrupt):
        print("Revue interrompue.", file=sys.stderr)
        return 2
    except (ReviewDenied, OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
