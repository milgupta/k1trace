"""Layer 3: worksheet population, plus a deliberately naive baseline.

The target is a small stand-in for a tax engine's K-1 input screens. It is not
any vendor's real schema. It keeps the two properties that make the real ones
hard: the 1065 and 1120S worksheets name the same concept differently, and
state amounts live in a separate grid from the federal lines.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .model import ClientContext, Draft, FieldEntry, Packet, Plan
from .plan import load_rules, make_plan, ptet_active, stated_ptet_shares

# Box label on the form -> field name on that entity type's worksheet.
FED_FIELDS: Dict[str, Dict[str, str]] = {
    "1065": {
        "1": "ordinary_business_income", "2": "net_rental_real_estate",
        "3": "other_net_rental", "4c": "guaranteed_payments", "5": "interest_income",
        "6a": "ordinary_dividends", "6b": "qualified_dividends", "7": "royalties",
        "8": "net_short_term_gain", "9a": "net_long_term_gain",
        "10": "net_section_1231_gain", "11": "other_income",
        "12": "section_179_deduction", "14a": "self_employment_earnings",
        "19a": "distributions_cash",
    },
    "1120S": {
        "1": "ordinary_income_scorp", "2": "rental_real_estate_scorp",
        "3": "other_rental_scorp", "4": "interest", "5a": "dividends_ordinary",
        "5b": "dividends_qualified", "6": "royalty_income", "7": "st_capital_gain",
        "8a": "lt_capital_gain", "9": "sec_1231_gain", "10": "other_income_scorp",
        "11": "sec_179", "16d": "distributions",
    },
}
GRID = "STATE_AMOUNTS"
RESIDENT = "RESIDENT_STATE"


def fed_worksheet(entity_type: str) -> str:
    return f"FED_K1_{entity_type}"


def _federal_entries(packet: Packet) -> List[FieldEntry]:
    fields = FED_FIELDS[packet.entity_type]
    out = []
    for box, cited in packet.federal.items():
        name = fields.get(box, f"unmapped_box_{box}")
        out.append(FieldEntry(
            fed_worksheet(packet.entity_type), name, "US", cited.amount, [cited.cite],
            ["US.federal_boxes"],
            f"Copied straight from box {box} of the federal form."))
    return out


def populate(packet: Packet, ctx: ClientContext, plan: Optional[Plan] = None,
             rules: Optional[Dict[str, Any]] = None) -> Draft:
    """Fill the worksheet by following the plan. Nothing is decided here."""
    rules = rules or load_rules()
    plan = plan or make_plan(packet, ctx, rules)
    entries = _federal_entries(packet)

    for supp in packet.supplements:
        st = supp.state
        decisions = plan.decisions_for(st)
        if "state_not_in_rules" in decisions:
            continue
        if "nonresident_state_grid" in decisions:
            for cls, cited in supp.sourced_income.items():
                entries.append(FieldEntry(
                    GRID, f"state_use_amount:{cls}", st, cited.amount, [cited.cite],
                    [f"{st}.nonresident.sourced"],
                    f"The owner does not live in {rules[st]['name']}, so {rules[st]['name']} "
                    "only taxes the money earned there. This goes on that state's "
                    "return. It is not added to the federal numbers a second time."))
            if supp.withholding is not None:
                entries.append(FieldEntry(
                    GRID, "state_tax_withheld", st, supp.withholding.amount,
                    [supp.withholding.cite], [f"{st}.nonresident.withholding"],
                    f"{rules[st]['name']} tax the business already took out. It counts as a "
                    "payment on that state's return."))
            if supp.composite_tax is not None:
                entries.append(FieldEntry(
                    GRID, "composite_tax_paid", st, supp.composite_tax.amount,
                    [supp.composite_tax.cite], [f"{st}.nonresident.composite"],
                    f"The business already paid {rules[st]['name']} tax on this owner's behalf."))
        target = RESIDENT if "resident_state_adjustments" in decisions else GRID
        for label, cited in supp.additions.items():
            entries.append(FieldEntry(
                target, f"addition:{label}", st, cited.amount, [cited.cite],
                [f"{st}.modifications"], f"{rules[st]['name']} requires this amount to be added back to income."))
        for label, cited in supp.subtractions.items():
            entries.append(FieldEntry(
                target, f"subtraction:{label}", st, cited.amount, [cited.cite],
                [f"{st}.modifications"],
                f"{rules[st]['name']} lets this amount be subtracted from income."))
        if target == RESIDENT and supp.withholding is not None:
            entries.append(FieldEntry(
                RESIDENT, "state_tax_withheld", st, supp.withholding.amount,
                [supp.withholding.cite], [f"{st}.resident"],
                f"{rules[st]['name']} tax the business already took out. It counts as a "
                "payment on the home-state return."))
        if supp.ptet_credit is not None and ptet_active(rules[st], packet.tax_year):
            cites = [supp.ptet_credit.cite]
            # A statement that gives the same amount supports the schedule line.
            cites += [n.partner_share_paid.cite for n in packet.ptet_notices
                      if n.state == st and n.partner_share_paid is not None
                      and n.partner_share_paid.amount == supp.ptet_credit.amount]
            entries.append(FieldEntry(
                target, "ptet_credit", st, supp.ptet_credit.amount, cites,
                [f"{st}.ptet.benefit"],
                f"The business paid {rules[st]['name']} tax for the owner, so the owner gets "
                "a credit for it. It is a credit, never income or tax withheld."))

    # A PTET amount that appears only in a statement, with no line on a state
    # schedule, is recorded as pending so the reviewer sees it next to the grid.
    with_credit = {s.state for s in packet.supplements if s.ptet_credit is not None}
    # Several statements about the same payment make one field, not several.
    for st in dict.fromkeys(n.state for n in packet.ptet_notices):
        shares = stated_ptet_shares(packet, st)
        if st in with_credit or st not in rules or len({c.amount for c in shares}) != 1:
            continue  # nothing stated, or amounts that conflict: the plan says so
        if not ptet_active(rules[st], packet.tax_year):
            continue
        target = RESIDENT if st == ctx.resident_state else GRID
        entries.append(FieldEntry(
            target, "ptet_paid_pending_confirmation", st,
            shares[0].amount, [c.cite for c in shares],
            [f"{st}.ptet.benefit"],
            f"The business says it paid {rules[st]['name']} tax for the owner, but "
            "no state form confirms the credit yet. Held until confirmed."))

    from .checks import run_checks  # local import: checks depends on this module
    draft = Draft(packet.packet_id, "planned", plan, entries, [])
    draft.flags = run_checks(packet, ctx, draft, rules)
    return draft


def populate_naive(packet: Packet, ctx: ClientContext,
                   rules: Optional[Dict[str, Any]] = None) -> Draft:
    """A one-pass router with no planning step.

    It reproduces the two routing failures Accrual's K-1 post describes, both
    of which come from defaulting to the resident path:
      1065:  state-sourced income is entered again on the federal lines.
      1120S: withholding is captured but the sourced income is left out.
    It also treats a PTET credit as if it were withholding. This baseline exists
    so the checks have something real to catch. It does not describe any product.
    """
    rules = rules or load_rules()
    entries = _federal_entries(packet)
    fields = FED_FIELDS[packet.entity_type]
    for supp in packet.supplements:
        st = supp.state
        if packet.entity_type == "1065":
            for cls, cited in supp.sourced_income.items():
                entries.append(FieldEntry(
                    fed_worksheet("1065"), fields["1"], "US", cited.amount,
                    [cited.cite], [], "Found an income number on a state page and added it to federal income."))
        paid = [c for c in (supp.withholding, supp.composite_tax, supp.ptet_credit) if c]
        for cited in paid:
            entries.append(FieldEntry(
                GRID, "state_tax_withheld", st, cited.amount, [cited.cite], [],
                "Found a tax number on a state page and recorded it as tax withheld."))
    from .checks import run_checks
    draft = Draft(packet.packet_id, "naive", None, entries, [])
    draft.flags = run_checks(packet, ctx, draft, rules)
    return draft
