"""Run every case through both routers and score them.

Three questions, in order of importance:
  1. Does the planned router produce the expected worksheet, field for field?
  2. When a draft is wrong, do the source-versus-destination checks say so
     without being told the answer? (Measured on the naive router's drafts.)
  3. Do the checks stay quiet when the draft is right? (False alarms.)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .checks import blocking
from .model import ClientContext, Draft, Packet, PriorYearItem
from .packet import read_packet
from .plan import load_rules
from .populate import populate, populate_naive

CASES_DIR = Path(__file__).resolve().parent.parent / "cases"


def context_from(d: Dict[str, Any]) -> ClientContext:
    prior = [PriorYearItem(**p) for p in d.get("prior_year", [])]
    return ClientContext(
        resident_state=d["resident_state"], moved_from=d.get("moved_from"),
        move_date=d.get("move_date"), disposed_eins=d.get("disposed_eins", []),
        prior_year=prior)


@dataclass
class Case:
    name: str
    title: str
    packet: Packet
    packet_text: str
    ctx: ClientContext
    expected: Dict[str, int]
    expected_flags: List[str]
    approved: bool


def load_case(path: Path) -> Case:
    meta = json.loads((path / "case.json").read_text(encoding="utf-8"))
    text = (path / "packet.txt").read_text(encoding="utf-8")
    return Case(path.name, meta["title"], read_packet(text, path.name), text,
                context_from(meta["context"]), meta["expected"],
                meta.get("expected_flags", []), meta.get("approved", True))


def load_cases(root: Path = CASES_DIR) -> List[Case]:
    return [load_case(p) for p in sorted(root.iterdir()) if (p / "case.json").exists()]


def field_score(got: Dict[str, int], want: Dict[str, int]) -> Tuple[int, int, int]:
    """(fields right, fields expected, fields in the draft that should not be)."""
    right = sum(1 for k, v in want.items() if got.get(k) == v)
    spurious = sum(1 for k in got if k not in want)
    return right, len(want), spurious


def run(root: Path = CASES_DIR) -> Dict[str, Any]:
    rules = load_rules()
    rows = []
    for case in load_cases(root):
        planned: Draft = populate(case.packet, case.ctx, rules=rules)
        naive: Draft = populate_naive(case.packet, case.ctx, rules=rules)
        p_right, total, p_extra = field_score(planned.as_map(), case.expected)
        n_right, _, n_extra = field_score(naive.as_map(), case.expected)
        codes = {f.code for f in planned.flags}
        rows.append({
            "case": case.name, "title": case.title, "approved": case.approved,
            "fields": total,
            "planned_right": p_right, "planned_extra": p_extra,
            "planned_exact": planned.as_map() == case.expected,
            "planned_errors": [f.code for f in blocking(planned.flags)],
            "flags_expected": case.expected_flags,
            "flags_missing": sorted(set(case.expected_flags) - codes),
            "naive_right": n_right, "naive_extra": n_extra,
            "naive_exact": naive.as_map() == case.expected,
            "naive_errors": sorted({f.code for f in blocking(naive.flags)}),
            "naive_warnings": sorted({f.code for f in naive.flags
                                      if f.severity == "warn"} - codes),
        })

    approved = [r for r in rows if r["approved"]]
    wrong_naive = [r for r in approved if not r["naive_exact"]]
    right_any = [r for r in approved if r["planned_exact"]]
    flag_total = sum(len(r["flags_expected"]) for r in approved)
    flag_missing = sum(len(r["flags_missing"]) for r in approved)
    summary = {
        "cases": len(approved),
        "unapproved_cases": len(rows) - len(approved),
        "fields": sum(r["fields"] for r in approved),
        "planned_exact_cases": len(right_any),
        "planned_fields_right": sum(r["planned_right"] for r in approved),
        "naive_exact_cases": sum(1 for r in approved if r["naive_exact"]),
        "naive_fields_right": sum(r["naive_right"] for r in approved),
        "naive_wrong_cases": len(wrong_naive),
        "naive_wrong_caught_by_checks": sum(1 for r in wrong_naive if r["naive_errors"]),
        "naive_wrong_warned_only": sum(1 for r in wrong_naive
                                       if not r["naive_errors"] and r["naive_warnings"]),
        "naive_wrong_missed": sum(1 for r in wrong_naive
                                  if not r["naive_errors"] and not r["naive_warnings"]),
        "false_alarms_on_correct_drafts": sum(1 for r in right_any if r["planned_errors"]),
        "judgment_flags_expected": flag_total,
        "judgment_flags_raised": flag_total - flag_missing,
    }
    return {"summary": summary, "cases": rows}


def format_table(result: Dict[str, Any]) -> str:
    s = result["summary"]
    lines = [
        f"{'case':<34}{'fields':>7}{'planned':>9}{'naive':>7}  naive draft caught by",
        "-" * 92,
    ]
    for r in result["cases"]:
        if r["naive_exact"]:
            caught = "(draft was correct)"
        elif r["naive_errors"]:
            caught = ", ".join(r["naive_errors"])
        elif r["naive_warnings"]:
            caught = "warning only: " + ", ".join(r["naive_warnings"])
        else:
            caught = "NOT CAUGHT"
        mark = "" if r["approved"] else " *"
        lines.append(f"{(r['case'] + mark):<34}{r['fields']:>7}"
                     f"{r['planned_right']:>6}/{r['fields']:<2}"
                     f"{r['naive_right']:>4}/{r['fields']:<2}  {caught}")
    lines += [
        "-" * 92,
        f"Cases: {s['cases']}   Expected fields: {s['fields']}",
        f"Planned router: {s['planned_exact_cases']}/{s['cases']} cases exact, "
        f"{s['planned_fields_right']}/{s['fields']} fields right",
        f"Naive router:   {s['naive_exact_cases']}/{s['cases']} cases exact, "
        f"{s['naive_fields_right']}/{s['fields']} fields right",
        f"Wrong naive drafts: {s['naive_wrong_cases']}. Blocked by an error flag: "
        f"{s['naive_wrong_caught_by_checks']}. Warning only: "
        f"{s['naive_wrong_warned_only']}. Missed: {s['naive_wrong_missed']}",
        f"False alarms (error flag on a correct draft): {s['false_alarms_on_correct_drafts']}",
        f"Judgment flags raised where a case expects one: "
        f"{s['judgment_flags_raised']}/{s['judgment_flags_expected']}",
    ]
    if s["unapproved_cases"]:
        lines.append(f"* {s['unapproved_cases']} case(s) from reviewer corrections "
                     "await approval and are not counted.")
    return "\n".join(lines)


def mutation_test(root: Path = CASES_DIR) -> Dict[str, Any]:
    """Break correct drafts on purpose and count how many breaks the checks see.

    The naive router only makes the mistakes I wrote into it, so it flatters
    the checks. This test is harsher: for every field of every correct draft it
    applies each kind of damage below, one at a time, and re-runs the checks
    with no knowledge of what was changed.
    """
    import copy
    from .checks import run_checks
    from .populate import FED_FIELDS, GRID, fed_worksheet

    rules = load_rules()
    kinds = ["drop_field", "change_amount", "move_to_federal_line",
             "move_to_other_state", "credit_as_withholding", "duplicate_field"]
    tally = {k: {"tried": 0, "error": 0, "warn": 0, "missed": 0} for k in kinds}
    missed_examples: List[str] = []
    for case in load_cases(root):
        if not case.approved:
            continue
        good = populate(case.packet, case.ctx, rules=rules)
        base = {(f.code, f.message) for f in good.flags}
        ws = fed_worksheet(case.packet.entity_type)
        first_fed = FED_FIELDS[case.packet.entity_type]["1"]
        for i, entry in enumerate(good.entries):
            for kind in kinds:
                entries = copy.deepcopy(good.entries)
                e = entries[i]
                if kind == "drop_field":
                    del entries[i]
                elif kind == "change_amount":
                    e.amount += 1000
                elif kind == "move_to_federal_line":
                    if e.worksheet != GRID:
                        continue
                    e.worksheet, e.field, e.state = ws, first_fed, "US"
                elif kind == "move_to_other_state":
                    if e.state == "US":
                        continue
                    e.state = "NJ" if e.state != "NJ" else "NY"
                elif kind == "credit_as_withholding":
                    if e.field != "ptet_credit":
                        continue
                    e.field = "state_tax_withheld"
                elif kind == "duplicate_field":
                    entries.append(copy.deepcopy(e))
                bad = Draft(good.packet_id, "mutated", good.plan, entries, [])
                new = [f for f in run_checks(case.packet, case.ctx, bad, rules)
                       if (f.code, f.message) not in base]
                t = tally[kind]
                t["tried"] += 1
                if any(f.severity == "error" for f in new):
                    t["error"] += 1
                elif new:
                    t["warn"] += 1
                else:
                    t["missed"] += 1
                    if len(missed_examples) < 8:
                        missed_examples.append(f"{case.name}: {kind} on {good.entries[i].key()}")
    total = {k: sum(t[k] for t in tally.values()) for k in ("tried", "error", "warn", "missed")}
    return {"by_kind": tally, "total": total, "missed_examples": missed_examples}


def format_mutations(result: Dict[str, Any]) -> str:
    lines = [f"{'damage applied to a correct draft':<36}{'tried':>7}{'error':>7}{'warn':>6}{'missed':>8}",
             "-" * 64]
    for kind, t in result["by_kind"].items():
        lines.append(f"{kind:<36}{t['tried']:>7}{t['error']:>7}{t['warn']:>6}{t['missed']:>8}")
    t = result["total"]
    lines += ["-" * 64,
              f"{'total':<36}{t['tried']:>7}{t['error']:>7}{t['warn']:>6}{t['missed']:>8}"]
    for ex in result["missed_examples"]:
        lines.append("missed: " + ex)
    return "\n".join(lines)
