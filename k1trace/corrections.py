"""Learning from reviewer corrections.

A reviewer never files a ticket saying what the draft got wrong. They just fix
the worksheet. So the signal is the difference between the draft and what was
filed. This module computes that difference, names each correction with a
pattern, and can save the corrected return as a regression case so the same
mistake cannot come back unnoticed.

The pattern names follow the ones in Accrual's "Compounding returns" post:
duplicate record, missing record, wrong merge, wrong location, wrong
granularity. `wrong_amount` is added for the plain case.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List


@dataclass
class Correction:
    pattern: str
    detail: str
    draft_keys: List[str]
    filed_keys: List[str]
    amount: int


def _parts(key: str) -> tuple:
    worksheet, state, field = key.split("|", 2)
    return worksheet, state, field


def diff(draft: Dict[str, int], filed: Dict[str, int]) -> List[Correction]:
    """Classify every difference between a draft and the filed worksheet."""
    out: List[Correction] = []
    extra = {k: v for k, v in draft.items() if k not in filed}
    missing = {k: v for k, v in filed.items() if k not in draft}
    changed = {k: (draft[k], filed[k]) for k in draft if k in filed and draft[k] != filed[k]}

    # Wrong location: the same amount exists on both sides under different keys.
    for mk, mv in list(missing.items()):
        match = next((ek for ek, ev in extra.items() if ev == mv), None)
        if match is not None:
            out.append(Correction(
                "wrong_location", f"{mv:,} was entered at {match} and belongs at {mk}.",
                [match], [mk], mv))
            del extra[match], missing[mk]

    # Wrong merge / granularity: several keys on one side sum to one on the other.
    for mk, mv in list(missing.items()):
        group = [ek for ek in extra if _parts(ek)[:2] == _parts(mk)[:2]]
        if len(group) > 1 and sum(extra[k] for k in group) == mv:
            out.append(Correction(
                "wrong_granularity",
                f"The draft split {mv:,} across {len(group)} fields; it was filed "
                f"as one amount at {mk}.", group, [mk], mv))
            for k in group:
                del extra[k]
            del missing[mk]
    for ek, ev in list(extra.items()):
        group = [mk for mk in missing if _parts(mk)[:2] == _parts(ek)[:2]]
        if len(group) > 1 and sum(missing[k] for k in group) == ev:
            out.append(Correction(
                "wrong_merge",
                f"The draft merged {ev:,} into {ek}; it was filed as "
                f"{len(group)} separate amounts.", [ek], group, ev))
            for k in group:
                del missing[k]
            del extra[ek]

    # Duplicate: a field holds its filed amount plus an amount that also sits
    # correctly somewhere else (the state-income-on-a-federal-line failure).
    for key, (dv, fv) in list(changed.items()):
        surplus = dv - fv
        twin = next((k for k, v in filed.items() if k != key and v == surplus), None)
        if twin is not None:
            out.append(Correction(
                "duplicate_record",
                f"{surplus:,} was counted twice: once at {twin} where it belongs "
                f"and again inside {key}.", [key], [key, twin], surplus))
            del changed[key]

    for key, (dv, fv) in changed.items():
        out.append(Correction("wrong_amount", f"{key}: draft {dv:,}, filed {fv:,}.",
                              [key], [key], fv - dv))
    for key, value in missing.items():
        out.append(Correction("missing_record",
                              f"{value:,} at {key} was not in the draft.", [], [key], value))
    for key, value in extra.items():
        out.append(Correction("duplicate_record",
                              f"{value:,} at {key} was removed before filing.",
                              [key], [], value))
    return out


def save_regression_case(case_dir: Path, packet_text: str, context: Dict,
                         filed: Dict[str, int], corrections: List[Correction],
                         title: str) -> Path:
    """Turn a corrected return into a case the evaluator will run from now on.

    The filed worksheet becomes the expected answer. A person still has to
    approve the case before it is trusted, so it is written with
    `"approved": false` and the evaluator reports unapproved cases separately.
    """
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "packet.txt").write_text(packet_text, encoding="utf-8")
    body = {
        "title": title,
        "origin": "reviewer_correction",
        "approved": False,
        "context": context,
        "expected": filed,
        "expected_flags": [],
        "corrections": [asdict(c) for c in corrections],
    }
    path = case_dir / "case.json"
    path.write_text(json.dumps(body, indent=2), encoding="utf-8")
    return path
