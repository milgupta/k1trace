"""Layer 2: planning.

Decides how the whole packet will be treated before a single field is filled.
The questions come straight from how a preparer thinks about a K-1: is this
state the client's resident state or not, did the entity elect a PTET and was
that election valid for this year, does the state need its own rows in the
state grid, and what has changed since last year.

State rules are data (rules/states.json), each with a source URL, so a CPA can
correct a rule without reading Python.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .model import Citation, Cited, ClientContext, Packet, Plan, PlanStep, PtetNotice

RULES_PATH = Path(__file__).resolve().parent.parent / "rules" / "states.json"


def load_rules(path: Path = RULES_PATH) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def ptet_active(rule: Dict[str, Any], tax_year: int) -> bool:
    """True when the state's elective PTET exists for this tax year."""
    ptet = rule.get("ptet") or {}
    if not ptet.get("exists"):
        return False
    for first, last in ptet.get("active_years", []):
        if tax_year >= first and (last is None or tax_year <= last):
            return True
    return False


def _rid(state: str, name: str) -> str:
    return f"{state}.{name}"


def _prior(ctx: ClientContext, ein: str):
    for item in ctx.prior_year:
        if item.ein == ein:
            return item
    return None


def stated_ptet_shares(packet: Packet, state: str) -> List[Cited]:
    """The owner's share of a state's PTET, once per statement that gives it."""
    return [n.partner_share_paid for n in packet.ptet_notices
            if n.state == state and n.partner_share_paid is not None]


def _combine_notices(notices: List[PtetNotice]) -> PtetNotice:
    """Read all statements about one state's PTET as one.

    A packet often spreads this over several sentences: one says the tax was
    elected, another that the prepayment was short. Each fact is taken from
    wherever it is stated, and one late payment outweighs any on time.
    """
    first = notices[0]
    timely = [n.paid_timely for n in notices if n.paid_timely is not None]
    return PtetNotice(
        first.state, first.tax_year,
        next((n.partner_share_paid for n in notices if n.partner_share_paid is not None), None),
        next((n.election_date for n in notices if n.election_date), None),
        all(timely) if timely else None, first.cite)


def _ptet_steps(packet: Packet, notices: List[PtetNotice], rule: Dict[str, Any],
                is_resident: bool, has_credit_line: bool) -> List[PlanStep]:
    notice = _combine_notices(notices)
    st = notice.state
    ptet = rule.get("ptet") or {}
    cites = [n.cite for n in notices]
    if not ptet_active(rule, packet.tax_year):
        return [PlanStep(
            st, "ptet_not_available",
            f"The packet reports a {st} PTET for {packet.tax_year}, but "
            f"{rule['name']} has no elective PTET for that year in the rule file. "
            "Do not claim a credit until the statement is confirmed.",
            [_rid(st, "ptet.years")], cites, needs_judgment=True)]

    steps = [PlanStep(
        st, "ptet_" + ptet["benefit"],
        f"{rule['name']} {ptet['name']}: the partner's benefit is a "
        f"{ptet['benefit'].replace('_', ' ')}"
        + (f", claimed on {ptet['claim_form']}" if ptet.get("claim_form") else "")
        + ". It goes in the PTET credit field, never in an income field.",
        [_rid(st, "ptet.benefit")], cites)]

    pre = ptet.get("prepayment")
    if pre and notice.paid_timely is False:
        if packet.tax_year <= pre["bars_election_through"]:
            steps.append(PlanStep(
                st, "ptet_election_may_be_invalid",
                f"The statement says the {st} prepayment due {pre['due']} was late "
                f"or short. Through {pre['bars_election_through']} that bars the "
                "election, so the credit may not exist. Confirm with the entity.",
                [_rid(st, "ptet.prepayment")], cites, needs_judgment=True))
        elif packet.tax_year >= pre["reduction_from"]:
            steps.append(PlanStep(
                st, "ptet_credit_reduced",
                f"The statement says the {st} prepayment due {pre['due']} was late "
                f"or short. From {pre['reduction_from']} the election stands but "
                f"the credit is reduced by {pre['reduction_pct_of_unpaid_share']}% "
                "of the partner's share of the unpaid amount. Get that amount.",
                [_rid(st, "ptet.prepayment")], cites, needs_judgment=True))
    elif pre and notice.paid_timely is None:
        steps.append(PlanStep(
            st, "ptet_timeliness_unknown",
            f"The packet does not say whether the {st} prepayment due {pre['due']} "
            "was made in full. That decides whether the credit is valid or "
            "reduced, so ask the entity before relying on the amount.",
            [_rid(st, "ptet.prepayment")], cites, needs_judgment=True))

    if ptet.get("late_election_allowed") and not has_credit_line:
        steps.append(PlanStep(
            st, "ptet_election_may_follow_k1",
            f"{rule['name']} allows the election after year end "
            f"({ptet.get('election_window', 'see rule')}), so the K-1 can be "
            "issued before the credit is known. Confirm the final amount.",
            [_rid(st, "ptet.election")], cites, needs_judgment=True))

    shares = sorted({c.amount for c in stated_ptet_shares(packet, st)})
    if len(shares) > 1 and not has_credit_line:
        steps.append(PlanStep(
            st, "ptet_statements_conflict",
            f"The packet gives different amounts for the owner's share of the {st} "
            f"PTET: {' and '.join(f'{n:,}' for n in shares)}. They may be separate "
            "payments or a correction, so none was entered. Ask the entity.",
            [_rid(st, "ptet.benefit")], cites, needs_judgment=True))

    if notice.partner_share_paid is None:
        steps.append(PlanStep(
            st, "ptet_amount_missing",
            f"A {st} PTET election is mentioned but no partner share is given.",
            [_rid(st, "ptet.benefit")], cites, needs_judgment=True))
    return steps


def make_plan(packet: Packet, ctx: ClientContext,
              rules: Optional[Dict[str, Any]] = None) -> Plan:
    """Build the routing plan for one packet."""
    rules = rules or load_rules()
    home = ctx.resident_state
    steps: List[PlanStep] = []
    fed_cites: List[Citation] = [c.cite for c in packet.federal.values()]

    steps.append(PlanStep(
        "US", f"federal_worksheet_{packet.entity_type}",
        "The federal boxes are copied onto the federal return as they are. "
        f"{home} is the home state and taxes all of it.",
        ["US.federal_boxes"], fed_cites[:1]))

    if ctx.moved_from:
        steps.append(PlanStep(
            home, "part_year_resident",
            f"The client moved from {ctx.moved_from} to {home}"
            + (f" on {ctx.move_date}" if ctx.move_date else "")
            + ". Both states need a part-year allocation that the K-1 cannot give.",
            ["US.residency_change"], [], needs_judgment=True))

    if packet.ein in ctx.disposed_eins:
        steps.append(PlanStep(
            "US", "interest_disposed",
            "The client reported disposing of this interest. Check basis, "
            "suspended losses and gain on disposition.",
            ["US.disposition"], [], needs_judgment=True))
    if packet.final_k1:
        steps.append(PlanStep(
            "US", "final_k1", "The K-1 is marked final. Do not roll it forward.",
            ["US.final_k1"], [], needs_judgment=True))

    notices: Dict[str, List[PtetNotice]] = {}
    for n in packet.ptet_notices:
        notices.setdefault(n.state, []).append(n)
    seen = set()
    for supp in packet.supplements:
        st = supp.state
        seen.add(st)
        rule = rules.get(st)
        cites = [c.cite for c in supp.sourced_income.values()]
        if rule is None:
            steps.append(PlanStep(
                st, "state_not_in_rules",
                f"{st} is not in the rule file. Nothing is routed automatically.",
                [], cites, needs_judgment=True))
            continue
        is_resident = st == home
        if supp.form_basis == "mixed":
            steps.append(PlanStep(
                st, "basis_conflict",
                f"The packet has {st} pages issued on both a resident and a "
                f"nonresident basis ({supp.form}). Confirm which one applies to "
                "this owner.",
                [_rid(st, "resident" if is_resident else "nonresident.sourced")],
                cites, needs_judgment=True))
        if is_resident:
            steps.append(PlanStep(
                st, "resident_state_adjustments",
                f"The owner lives in {rule['name']}, so {rule['name']} taxes all of "
                "their income starting from the federal numbers. Only its "
                "adjustments and credits are taken from this page.",
                [_rid(st, "resident")], cites))
            if supp.form_basis == "nonresident":
                steps.append(PlanStep(
                    st, "basis_conflict",
                    f"The {supp.form} was issued on a nonresident basis but the "
                    f"client is a {st} resident. The entity may have the wrong "
                    "address, and withholding may have been taken in error.",
                    [_rid(st, "resident")], cites, needs_judgment=True))
        else:
            classes = bool((rule.get("nonresident") or {}).get("income_classes"))
            steps.append(PlanStep(
                st, "nonresident_state_grid",
                f"The owner lives in {home}, not {rule['name']}, so {rule['name']} "
                "taxes only the money earned there. Each of those amounts goes on "
                f"the {rule['name']} return"
                + (", kept in its separate income class because "
                   f"{rule['name']} does not net classes" if classes else "")
                + ". It is not added to the federal lines.",
                [_rid(st, "nonresident.sourced")], cites))
            if supp.form_basis == "resident":
                steps.append(PlanStep(
                    st, "basis_conflict",
                    f"The {supp.form} was issued on a resident basis but the client "
                    f"lives in {home}. Ask the entity for a nonresident schedule.",
                    [_rid(st, "nonresident.sourced")], cites, needs_judgment=True))
            if supp.withholding is not None:
                steps.append(PlanStep(
                    st, "nonresident_withholding",
                    f"{rule['name']} tax the business already took out counts as "
                    f"a payment on the {rule['name']} return.",
                    [_rid(st, "nonresident.withholding")], [supp.withholding.cite]))
            if supp.composite_tax is not None:
                steps.append(PlanStep(
                    st, "composite_return",
                    f"The entity paid {st} tax on a composite return. Whether the "
                    f"client still files in {st} depends on their other {st} income.",
                    [_rid(st, "nonresident.composite")], [supp.composite_tax.cite],
                    needs_judgment=True))
            paid = supp.withholding or supp.composite_tax or supp.ptet_credit
            if paid is not None:
                credit = rules.get(home, {}).get("other_state_credit", {})
                ptet_ok = credit.get("allows_other_state_ptet", "unknown")
                steps.append(PlanStep(
                    home, "other_state_tax_credit",
                    f"Tax paid to {st} may support a {home} resident credit for "
                    "tax paid to another state"
                    + (f". For another state's PTET, {home}'s position in the rule "
                       f"file is: {ptet_ok}" if supp.ptet_credit else "")
                    + ". The credit is limited by the resident return, so it is "
                    "computed there.",
                    [_rid(home, "other_state_credit")], [paid.cite],
                    needs_judgment=True))

        if supp.ptet_credit is not None or st in notices:
            stated = notices.get(st) or [PtetNotice(
                st, packet.tax_year, supp.ptet_credit, None, None,
                supp.ptet_credit.cite)]  # type: ignore[union-attr]
            steps.extend(_ptet_steps(packet, stated, rule, is_resident,
                                     supp.has_ptet_line))

    for st, stated in notices.items():
        if st in seen:
            continue
        rule = rules.get(st)
        if rule is None:
            steps.append(PlanStep(st, "state_not_in_rules",
                                  f"{st} is not in the rule file.", [], [n.cite for n in stated],
                                  needs_judgment=True))
            continue
        steps.append(PlanStep(
            st, "ptet_notice_without_supplement",
            f"A {st} PTET statement is attached but there is no {st} K-1 "
            "schedule. The credit cannot be tied to sourced income.",
            [_rid(st, "ptet.benefit")], [n.cite for n in stated], needs_judgment=True))
        steps.extend(_ptet_steps(packet, stated, rule, st == home, False))

    prior = _prior(ctx, packet.ein)
    if prior is not None:
        now_states = {s.state for s in packet.supplements}
        for st in sorted(set(prior.states) - now_states):
            steps.append(PlanStep(
                st, "state_dropped_since_prior_year",
                f"Last year's K-1 had {st}-sourced income of "
                f"{prior.states[st]:,}. This year's packet has no {st} schedule. "
                "Confirm it was not left out of the packet.",
                ["US.prior_year"], [], needs_judgment=True))
        for st in sorted(now_states - set(prior.states)):
            steps.append(PlanStep(
                st, "state_new_since_prior_year",
                f"{st} is new this year for this entity.", ["US.prior_year"], []))
        for st in sorted(set(prior.ptet_states) - set(notices)
                         - {s.state for s in packet.supplements if s.has_ptet_line}):
            steps.append(PlanStep(
                st, "ptet_dropped_since_prior_year",
                f"Last year carried a {st} PTET credit and this year's packet "
                "shows none. Do not carry last year's credit forward.",
                ["US.prior_year"], [], needs_judgment=True))
    elif ctx.prior_year:
        steps.append(PlanStep(
            "US", "entity_new_since_prior_year",
            "No K-1 from this EIN was on last year's return.", ["US.prior_year"], []))

    return Plan(packet.packet_id, home, steps)
