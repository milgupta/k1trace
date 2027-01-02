"""Reviewer checks: compare the source packet with the worksheet destination.

These do not know how a draft was produced and do not know the right answer.
They only ask the questions a careful reviewer asks: did every number on the
packet land somewhere, did it land in the right kind of field, and does the
federal worksheet still tie to the federal K-1. That independence is the
point: the same checks run on the planned draft, on the naive draft, and would
run on a draft from any other tool.
"""
from __future__ import annotations

from typing import Any, Dict, List, Set

from .model import Cited, ClientContext, Draft, Flag, Packet
from .populate import FED_FIELDS, GRID, RESIDENT, fed_worksheet

VARIANCE_PCT = 50   # year-over-year change that earns an info flag
VARIANCE_MIN = 5000  # ignore swings smaller than this many dollars


def _cited_lines(draft: Draft) -> Set[tuple]:
    return {(c.page, c.line) for e in draft.entries for c in e.cites}


def _all_cited(packet: Packet) -> List[tuple]:
    """Every amount the reader extracted, with a label for messages."""
    out: List[tuple] = [(f"federal box {b}", "US", c) for b, c in packet.federal.items()]
    for s in packet.supplements:
        out += [(f"{s.state} sourced {k} income", s.state, c)
                for k, c in s.sourced_income.items()]
        out += [(f"{s.state} addition {k}", s.state, c) for k, c in s.additions.items()]
        out += [(f"{s.state} subtraction {k}", s.state, c)
                for k, c in s.subtractions.items()]
        for label, c in (("withholding", s.withholding), ("composite tax", s.composite_tax),
                         ("PTET credit", s.ptet_credit)):
            if c is not None:
                out.append((f"{s.state} {label}", s.state, c))
    for n in packet.ptet_notices:
        if n.partner_share_paid is not None:
            out.append((f"{n.state} PTET share paid", n.state, n.partner_share_paid))
    return out


def run_checks(packet: Packet, ctx: ClientContext, draft: Draft,
               rules: Dict[str, Any]) -> List[Flag]:
    flags: List[Flag] = []
    amounts = draft.as_map()
    home = ctx.resident_state
    ws = fed_worksheet(packet.entity_type)

    # 1. Federal tie-out: each federal field must equal its box, to the dollar.
    for box, cited in packet.federal.items():
        name = FED_FIELDS[packet.entity_type].get(box, f"unmapped_box_{box}")
        got = amounts.get(f"{ws}|US|{name}")
        if name.startswith("unmapped_box_"):
            flags.append(Flag("FED_BOX_UNMAPPED", "warn", "US",
                              f"Box {box} has no field on the {packet.entity_type} "
                              "worksheet. Enter it by hand.", [cited.cite]))
        if got != cited.amount:
            shown = "nothing" if got is None else f"{got:,}"
            flags.append(Flag(
                "FED_TIE_OUT", "error", "US",
                f"Box {box} on the form says {cited.amount:,}, but the federal return "
                f"shows {shown} for it. A state number was probably added on top of "
                "the federal one.", [cited.cite]))

    # 2. Nonresident completeness: sourced income must reach the state grid.
    for s in packet.supplements:
        if s.state == home or s.state not in rules:
            continue
        for cls, cited in s.sourced_income.items():
            if amounts.get(f"{GRID}|{s.state}|state_use_amount:{cls}") != cited.amount:
                flags.append(Flag(
                    "STATE_INCOME_OMITTED", "error", s.state,
                    f"{cited.amount:,} of {cls} income earned in "
                    f"{rules[s.state]['name']} is on the form but never reached the "
                    f"{rules[s.state]['name']} return.", [cited.cite]))
        paid = s.withholding or s.composite_tax
        has_income = any(k.startswith(f"{GRID}|{s.state}|state_use_amount:")
                         for k in amounts)
        unsettled = any(c.is_income for c in s.conflicts)  # reported in check 3b2
        if paid is not None and not has_income and not unsettled:
            flags.append(Flag(
                "WITHHOLDING_WITHOUT_INCOME", "error", s.state,
                f"{rules[s.state]['name']} tax is recorded as paid, but no "
                f"{rules[s.state]['name']} income is recorded with it.",
                [paid.cite]))

    # 3. A PTET credit must sit in a PTET field and nowhere else.
    for s in packet.supplements:
        if s.ptet_credit is None:
            continue
        where = [e for e in draft.entries
                 if s.ptet_credit.cite in e.cites and not e.field.startswith("ptet_")]
        for e in where:
            flags.append(Flag(
                "PTET_MISROUTED", "error", s.state,
                f"A {s.state} credit of {s.ptet_credit.amount:,} was recorded as "
                "tax withheld. It is a credit for tax the business paid, which is "
                "treated differently.",
                [s.ptet_credit.cite]))

    # 3b. A PTET statement and the state schedule must agree on the amount.
    for n in packet.ptet_notices:
        for s in packet.supplements:
            if (s.state == n.state and s.ptet_credit is not None
                    and n.partner_share_paid is not None
                    and s.ptet_credit.amount != n.partner_share_paid.amount):
                flags.append(Flag(
                    "PTET_AMOUNT_MISMATCH", "warn", s.state,
                    f"The {s.form} shows a PTET credit of {s.ptet_credit.amount:,} "
                    f"but the statement gives {n.partner_share_paid.amount:,}. Tax "
                    "paid and credit allowed can differ, so confirm which applies.",
                    [s.ptet_credit.cite, n.partner_share_paid.cite]))

    # 3b2. Lines that fill the same field must agree, on one page or across pages.
    clashes = [("US", "federal form", c) for c in packet.conflicts]
    clashes += [(s.state, f"{s.state} schedule", c) for s in packet.supplements for c in s.conflicts
                if not (s.state == home and c.is_income)]  # not entered for a resident
    for state, form, conflict in clashes:
        if conflict.one_page:
            shown = " and ".join(f"{c.amount:,}" for c in conflict.amounts)
            flags.append(Flag(
                "SAME_FIELD_TWICE", "error", state,
                f"The {form} has more than one line for {conflict.item} on page "
                f"{conflict.amounts[0].cite.page}: {shown}. They may need adding up, or one may "
                "correct another, so none was entered. Work out the right amount and enter it by hand.",
                [c.cite for c in conflict.amounts]))
        else:
            shown = " and ".join(f"{c.amount:,} (page {c.cite.page})" for c in conflict.amounts)
            flags.append(Flag(
                "STATE_PAGES_CONFLICT", "error", state,
                f"The {state} pages give different amounts for {conflict.item}: {shown}. "
                "They may be parts of one total or a correction, so none was entered. "
                "Work out the right amount and enter it by hand.",
                [c.cite for c in conflict.amounts]))

    # 3c. Citation integrity: a field must hold the amount on the line it
    # cites, and a state field must cite a page that belongs to that state.
    source = {(c.cite.page, c.cite.line): (state, c.amount)
              for _, state, c in _all_cited(packet)}
    for e in draft.entries:
        if len(e.cites) == 0:
            flags.append(Flag("NO_SOURCE", "error", e.state,
                              f"'{e.field}' holds {e.amount:,} with no source line."))
            continue
        src_state, src_amount = source.get((e.cites[0].page, e.cites[0].line),
                                           (e.state, e.amount))
        if src_amount != e.amount:
            flags.append(Flag(
                "AMOUNT_ALTERED", "error", e.state,
                f"'{e.field}' holds {e.amount:,} but the line it cites says "
                f"{src_amount:,}.", [e.cites[0]]))
        if e.state != "US" and src_state != e.state:
            flags.append(Flag(
                "STATE_MISMATCH", "error", e.state,
                f"'{e.field}' is entered for {e.state} but its source line is a "
                f"{src_state} amount.", [e.cites[0]]))

    # 3d. One source line, one field. The mutation test found that a payment
    # or credit entered twice passed every other check, so this one exists.
    seen_lines: Dict[tuple, str] = {}
    for e in draft.entries:
        if not e.cites:
            continue
        line = (e.cites[0].page, e.cites[0].line)
        if line in seen_lines:
            flags.append(Flag(
                "SOURCE_USED_TWICE", "error", e.state,
                f"The same source line feeds both '{seen_lines[line]}' and "
                f"'{e.field}'. An amount may be counted twice.", [e.cites[0]]))
        else:
            seen_lines[line] = e.field

    # 4. Coverage: every amount read from the packet is used or explained.
    used = _cited_lines(draft)
    for label, state, cited in _all_cited(packet):
        if state == home and " sourced " in label:
            continue  # resident return starts from federal; not entered again
        if label.endswith("PTET share paid") and any(
                s.state == state and s.ptet_credit is not None
                for s in packet.supplements):
            continue  # compared with the schedule line in check 3b instead
        if (cited.cite.page, cited.cite.line) not in used:
            flags.append(Flag(
                "AMOUNT_NOT_ROUTED", "warn", state,
                f"{label} of {cited.amount:,} is on the form but was not used "
                "anywhere on the tax return.", [cited.cite]))

    # 5. Lines the reader could not interpret are never silently dropped.
    for cite in packet.unread:
        flags.append(Flag("LINE_NOT_UNDERSTOOD", "warn", "US",
                          f"Could not interpret: '{cite.text}'", [cite]))

    # 5a. Two independent readings of the page disagreed. The other checks only
    # compare the worksheet with the first reading, so a misread amount would
    # pass them all. This is the one check that goes back to the page.
    for cite in packet.disputes:
        flags.append(Flag("READERS_DISAGREE", "error", "US", cite.text, [cite]))

    # 5b. A note the reader could not turn into numbers still reaches a person.
    for cite in packet.footnotes:
        flags.append(Flag("NOTE_TO_READ", "warn", "US",
                          f"The packet has a note a person should read: '{cite.text}'", [cite]))

    # 6. Sourced income larger than the federal total deserves a look.
    fed_total = sum(c.amount for b, c in packet.federal.items()
                    if b in ("1", "2", "3", "5", "6a", "7", "8", "9a", "10", "11",
                             "4", "4c", "5a", "6", "8a", "9"))
    for s in packet.supplements:
        st_total = sum(c.amount for c in s.sourced_income.values())
        if fed_total > 0 and st_total > fed_total and not packet.conflicts:
            flags.append(Flag(
                "STATE_EXCEEDS_FEDERAL", "info", s.state,
                f"{s.state}-sourced income ({st_total:,}) exceeds the federal income "
                f"boxes ({fed_total:,}). State and federal rules can differ, so this "
                "may be right, but confirm it.",
                [c.cite for c in s.sourced_income.values()]))

    # 7. Year-over-year reasonableness against last year's return.
    prior = next((p for p in ctx.prior_year if p.ein == packet.ein), None)
    if prior is not None:
        for box, cited in packet.federal.items():
            before = prior.federal.get(box)
            if before is None or abs(cited.amount - before) < VARIANCE_MIN:
                continue
            flipped = (before < 0) != (cited.amount < 0)
            big = before != 0 and abs(cited.amount - before) * 100 > VARIANCE_PCT * abs(before)
            if flipped or big:
                flags.append(Flag(
                    "PRIOR_YEAR_VARIANCE", "info", "US",
                    f"Box {box} moved from {before:,} last year to {cited.amount:,}.",
                    [cited.cite]))

    # 8. Anything the plan marked as a judgment call becomes a flag.
    if draft.plan is not None:
        for step in draft.plan.steps:
            if step.needs_judgment:
                flags.append(Flag("PLAN_" + step.decision.upper(), "warn", step.state,
                                  step.explanation, step.cites))
    return flags


def blocking(flags: List[Flag]) -> List[Flag]:
    return [f for f in flags if f.severity == "error"]
