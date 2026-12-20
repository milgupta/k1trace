"""Command line: python3 -m k1trace <command>."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .corrections import diff, save_regression_case
from .evaluate import (CASES_DIR, ai_eval, ai_mutation_test, format_ai_eval,
                       format_ai_mutations, format_mutations,
                       format_table, load_case, mutation_test, run)
from .plan import load_rules
from .populate import populate, populate_naive


def cmd_explain(name: str, router: str) -> int:
    case = load_case(CASES_DIR / name)
    rules = load_rules()
    make = populate if router == "planned" else populate_naive
    draft = make(case.packet, case.ctx, rules=rules)
    p = case.packet
    print(f"{case.title}\n{p.entity_name} ({p.entity_type}, EIN {p.ein}), tax year "
          f"{p.tax_year}. Client resident state: {case.ctx.resident_state}.\n")
    if draft.plan:
        print("PLAN")
        for i, step in enumerate(draft.plan.steps, 1):
            mark = "  [needs judgment]" if step.needs_judgment else ""
            print(f" {i}. [{step.state}] {step.explanation}{mark}")
            for rid in step.rule_ids:
                st, _, key = rid.partition(".")
                src = rules.get(st, {}).get("sources", {}).get(key)
                if src and src.get("url"):
                    print(f"      rule {rid} ({src['level']}): {src['url']}")
        print()
    print("WORKSHEET")
    for e in draft.entries:
        where = ", ".join(c.short() for c in e.cites)
        print(f" {e.worksheet:<15} {e.state:<3} {e.field:<38} {e.amount:>10,}   from {where}")
        print(f"      {e.why}")
    print("\nFLAGS" if draft.flags else "\nFLAGS\n none")
    for f in draft.flags:
        where = ", ".join(c.short() for c in f.cites)
        print(f" {f.severity.upper():<5} {f.code} [{f.state}] {f.message}"
              + (f" ({where})" if where else ""))
    return 0


def cmd_diff(name: str, filed_path: str, save_as: str) -> int:
    case = load_case(CASES_DIR / name)
    draft = populate_naive(case.packet, case.ctx)
    filed = json.loads(Path(filed_path).read_text()) if filed_path else case.expected
    found = diff(draft.as_map(), filed)
    print(f"{len(found)} correction(s) between the naive draft and the filed worksheet:")
    for c in found:
        print(f" {c.pattern:<18} {c.detail}")
    if save_as:
        meta = json.loads((CASES_DIR / name / "case.json").read_text())
        path = save_regression_case(CASES_DIR / save_as, case.packet_text,
                                    meta["context"], filed, found,
                                    f"Regression from a correction to {name}")
        print(f"saved unapproved regression case: {path}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="k1trace", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("evaluate", help="score both routers on every case")
    sub.add_parser("mutate", help="damage correct drafts and count what the checks catch")
    ex = sub.add_parser("explain", help="show the plan, worksheet and flags for a case")
    ex.add_argument("case")
    ex.add_argument("--router", choices=["planned", "naive"], default="planned")
    df = sub.add_parser("diff", help="classify corrections between a draft and a filed worksheet")
    df.add_argument("case")
    df.add_argument("--filed", default="", help="JSON map of the filed worksheet")
    df.add_argument("--save-as", default="", help="save as a regression case with this name")
    ae = sub.add_parser("ai-eval", help="have Claude read every sample PDF and score it (uses the API)")
    ae.add_argument("--only", default="", help="only cases whose name contains this")
    ae.add_argument("--scans", action="store_true", help="use the image-only, photocopied versions")
    sub.add_parser("ai-mutate", help="corrupt Claude's saved readings and count what the checks catch")
    rd = sub.add_parser("read", help="have Claude read one K-1 PDF and explain the result")
    rd.add_argument("pdf")
    rd.add_argument("--home", default="", help="owner's home state; default is the address on the form")
    sv = sub.add_parser("serve", help="open the review screen")
    sv.add_argument("--port", type=int, default=8766)
    args = ap.parse_args(argv)

    if args.cmd == "evaluate":
        print(format_table(run()))
    elif args.cmd == "mutate":
        print(format_mutations(mutation_test()))
    elif args.cmd == "explain":
        return cmd_explain(args.case, args.router)
    elif args.cmd == "diff":
        return cmd_diff(args.case, args.filed, args.save_as)
    elif args.cmd == "ai-eval":
        from .reader_ai import ReaderError
        try:
            print(format_ai_eval(ai_eval(only=args.only, scans=args.scans)))
        except ReaderError as exc:
            print(f"AI reader: {exc}")
            return 1
    elif args.cmd == "ai-mutate":
        print("Checks only (one reading):")
        print(format_ai_mutations(ai_mutation_test(use_second_reading=False)))
        print("\nChecks plus a second independent reading of the page:")
        print(format_ai_mutations(ai_mutation_test(use_second_reading=True)))
    elif args.cmd == "read":
        from .model import ClientContext
        from .reader_ai import ReaderError, read_pdf
        try:
            packet, data, info = read_pdf(Path(args.pdf))
        except ReaderError as exc:
            print(f"AI reader: {exc}")
            return 1
        home = (args.home or data.get("owner_state") or "").upper()
        if not home:
            print("No home state on the form. Pass --home XX.")
            return 1
        draft = populate(packet, ClientContext(home))
        print(f"Read by {info['model']} in {info['seconds']}s. Owner home state: {home}.\n")
        for e in draft.entries:
            print(f" {e.worksheet:<15} {e.state:<3} {e.field:<38} {e.amount:>10,}   page {e.cites[0].page}")
        for f in draft.flags:
            print(f" {f.severity.upper():<5} {f.code} [{f.state}] {f.message}")
    elif args.cmd == "serve":
        from .server import serve
        serve(args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
