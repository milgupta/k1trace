"""Layer 1: document understanding.

Reads a K-1 packet that has already been turned into text, one page per block,
and relates the pieces: the federal K-1, each state supplement, PTET statements
and free-text footnotes. In production this layer is where a vision model
belongs. Here it is deterministic so the two layers after it can be tested
exactly. What it must never do is drop a line quietly: anything it cannot
interpret is kept in `Packet.unread` and becomes a reviewer flag later.
"""
from __future__ import annotations

import re
from typing import Dict, Iterator, List, Optional, Tuple

from .model import Citation, Cited, Packet, PageConflict, PtetNotice, StateSupplement

PAGE_RE = re.compile(r"^===\s*PAGE\s+(\d+)\s*\|\s*(.+?)\s*\|\s*(\d{4})\s*===\s*$")
STATES = {
    "CA": "California", "IL": "Illinois", "MD": "Maryland", "MI": "Michigan",
    "MN": "Minnesota", "NJ": "New Jersey", "NY": "New York", "PA": "Pennsylvania",
}
PTET_WORDS = re.compile(
    r"pass[- ]through entity (?:elective )?tax|\bPTE elective tax\b|flow[- ]through entity tax|\bPTET\b|\bFTE tax\b|\bPTE tax\b",
    re.I,
)
MONEY_RE = re.compile(r"\(?-?\$?\s*[\d,]+\)?")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def parse_money(text: str) -> int:
    """'84,278' -> 84278, '(1,200)' -> -1200. Whole dollars, as K-1s report."""
    t = text.strip().replace("$", "").replace(",", "").replace(" ", "")
    negative = t.startswith("(") and t.endswith(")") or t.startswith("-")
    digits = re.sub(r"[^\d]", "", t)
    if not digits:
        raise ValueError(f"not an amount: {text!r}")
    return -int(digits) if negative else int(digits)


def _split_pages(text: str) -> List[Tuple[int, str, int, List[str]]]:
    pages: List[Tuple[int, str, int, List[str]]] = []
    for raw in text.splitlines():
        m = PAGE_RE.match(raw.strip())
        if m:
            pages.append((int(m.group(1)), m.group(2), int(m.group(3)), []))
        elif pages and raw.strip():
            pages[-1][3].append(raw.rstrip())
    if not pages:
        raise ValueError("packet has no '=== PAGE n | title | year ===' headers")
    return pages


def _state_of(title: str) -> Optional[str]:
    first = title.split()[0].upper()
    return first if first in STATES else None


def _find_state(text: str) -> Optional[str]:
    for code, name in STATES.items():
        if re.search(rf"\b{name}\b", text, re.I) or re.search(rf"\b{code}\b", text):
            return code
    return None


def _ptet_from_text(text: str, year: int, cite: Citation) -> Optional[PtetNotice]:
    """Pull a PTET statement out of a sentence. Returns None if it is not one."""
    if not PTET_WORDS.search(text):
        return None
    state = _find_state(text)
    if state is None:
        return None
    date = DATE_RE.search(text)
    without_dates = DATE_RE.sub(" ", text)
    without_year = re.sub(r"\b(19|20)\d{2}\b", " ", without_dates)
    amounts = [a for a in MONEY_RE.findall(without_year) if re.search(r"\d", a)]
    share = Cited(parse_money(amounts[-1]), cite) if amounts else None
    timely: Optional[bool] = None
    if re.search(r"\bnot timely\b|\blate\b|\bunderpaid\b|after the due date", text, re.I):
        timely = False
    elif re.search(r"\btimely\b|\bon time\b|by the due date", text, re.I):
        timely = True
    return PtetNotice(state, year, share, date.group(1) if date else None, timely, cite)


def file_line(slots: Dict[str, Cited], key: str, item: str, found: Cited,
              conflicts: List[PageConflict]) -> bool:
    """Put one line read from a page into its slot, without losing an earlier one.

    A form can have two lines for what is one field here, such as short-term
    and long-term gains, or box 11 with two codes. Adding them up would be a
    guess, and keeping either one understates the total. So if the amounts
    differ, neither stays and a person decides. Returns False for a repeat of
    the same amount, which the caller reports as a line it did not use.
    """
    clash = next((c for c in conflicts if c.item == item), None)
    if clash is not None:
        clash.amounts.append(found)
    elif key not in slots:
        slots[key] = found
    elif slots[key].amount == found.amount:
        return False
    else:
        conflicts.append(PageConflict(item, [slots.pop(key), found]))
    return True


# Slot on a StateSupplement -> what a person calls the line.
STATE_SLOTS = {"sourced_income": "{} income", "additions": "addition {}", "subtractions": "subtraction {}",
               "withholding": "withholding", "composite_tax": "composite tax", "ptet_credit": "PTET credit"}


def file_state_line(supp: StateSupplement, name: str, label: str, found: Cited) -> bool:
    """`file_line` for a state schedule. `label` is "" for the one-amount slots."""
    item = STATE_SLOTS[name].format(label)
    slot = getattr(supp, name)
    if isinstance(slot, dict):
        return file_line(slot, label, item, found, supp.conflicts)
    slots = {} if slot is None else {"": slot}
    used = file_line(slots, "", item, found, supp.conflicts)
    setattr(supp, name, slots.get(""))
    return used


def _state_lines(supp: StateSupplement) -> Iterator[Tuple[str, str, Cited]]:
    """Every amount on one schedule as (slot, label, amount)."""
    for name in STATE_SLOTS:
        slot = getattr(supp, name)
        if isinstance(slot, dict):
            yield from ((name, label, cited) for label, cited in slot.items())
        elif slot is not None:
            yield name, "", slot


def combine_state_pages(pages: List[StateSupplement]) -> List[StateSupplement]:
    """Read all pages of one state's schedule as one schedule.

    Continuation pages repeat totals. The same amount for the same line is one
    amount that cites every page. Different amounts could be parts of a total
    or a correction, so none is kept and a person decides.
    """
    by_state: Dict[str, List[StateSupplement]] = {}
    for page in pages:
        by_state.setdefault(page.state, []).append(page)
    out: List[StateSupplement] = []
    for state, group in by_state.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        known = {p.form_basis for p in group} - {"unknown"}
        supp = StateSupplement(
            state, " and ".join(dict.fromkeys(p.form for p in group)), group[0].page,
            "unknown" if not known else known.pop() if len(known) == 1 else "mixed")
        slots: Dict[str, Tuple[str, str]] = {}
        found: Dict[str, List[Cited]] = {}
        for page in group:
            for name, label, cited in _state_lines(page):
                item = STATE_SLOTS[name].format(label)
                slots[item] = (name, label)
                found.setdefault(item, []).append(cited)
            for clash in page.conflicts:
                found.setdefault(clash.item, []).extend(clash.amounts)
        for item, amounts in found.items():
            if len({c.amount for c in amounts}) > 1:
                supp.conflicts.append(PageConflict(item, amounts))
                continue
            first, *rest = amounts
            file_state_line(supp, *slots[item], Cited(
                first.amount, first.cite, (*first.also, *(cite for c in rest for cite in c.cites))))
        out.append(supp)
    return out


def read_packet(text: str, packet_id: str = "packet") -> Packet:
    """Parse packet text into a `Packet`. Every amount keeps its citation."""
    header: Dict[str, str] = {}
    federal: Dict[str, Cited] = {}
    supplements: List[StateSupplement] = []
    notices: List[PtetNotice] = []
    footnotes: List[Citation] = []
    unread: List[Citation] = []
    conflicts: List[PageConflict] = []
    pages_out = []
    entity_type, tax_year = "", 0

    for number, title, year, lines in _split_pages(text):
        pages_out.append({"page": number, "title": title, "year": year, "lines": lines})
        state = _state_of(title)
        is_federal = "Schedule K-1" in title and state is None
        supp: Optional[StateSupplement] = None
        if is_federal:
            entity_type = "1120S" if "1120" in title else "1065"
            tax_year = year
        elif state and not re.search(r"statement|notice", title, re.I):
            supp = StateSupplement(state, title, number, "unknown")
            supplements.append(supp)

        for idx, line in enumerate(lines, start=1):
            cite = Citation(number, idx, title, line.strip())
            parts = [p.strip() for p in line.split("|")]
            head = parts[0].lower()
            kept = True
            try:
                if is_federal and ":" in line and "|" not in line:
                    k, v = line.split(":", 1)
                    header[k.strip().lower()] = v.strip()
                elif is_federal and head.startswith("box ") and len(parts) == 3:
                    box = parts[0][4:].strip()
                    kept = file_line(federal, box, f"box {box}", Cited(parse_money(parts[2]), cite), conflicts)
                elif supp is not None and head.startswith("basis:"):
                    supp.form_basis = line.split(":", 1)[1].strip().lower()
                elif supp is not None and head == "income" and len(parts) == 3:
                    kept = file_state_line(supp, "sourced_income", parts[1].lower(), Cited(parse_money(parts[2]), cite))
                elif supp is not None and head == "withholding" and len(parts) == 2:
                    kept = file_state_line(supp, "withholding", "", Cited(parse_money(parts[1]), cite))
                elif supp is not None and head == "composite tax" and len(parts) == 2:
                    kept = file_state_line(supp, "composite_tax", "", Cited(parse_money(parts[1]), cite))
                elif supp is not None and head == "ptet credit" and len(parts) == 2:
                    kept = file_state_line(supp, "ptet_credit", "", Cited(parse_money(parts[1]), cite))
                elif supp is not None and head == "addition" and len(parts) == 3:
                    kept = file_state_line(supp, "additions", parts[1].lower(), Cited(parse_money(parts[2]), cite))
                elif supp is not None and head == "subtraction" and len(parts) == 3:
                    kept = file_state_line(supp, "subtractions", parts[1].lower(), Cited(parse_money(parts[2]), cite))
                else:
                    notice = _ptet_from_text(line, year, cite)
                    if notice is not None:
                        notices.append(notice)
                    elif re.search(r"footnote|statement|notice", title, re.I):
                        footnotes.append(cite)
                    else:
                        unread.append(cite)
            except ValueError:
                kept = False
            if not kept:
                unread.append(cite)

    if not entity_type:
        raise ValueError("packet has no federal Schedule K-1 page")
    return Packet(
        packet_id=packet_id,
        entity_name=header.get("entity", ""),
        ein=header.get("ein", ""),
        entity_type=entity_type,
        tax_year=tax_year,
        partner_name=header.get("partner", header.get("shareholder", "")),
        final_k1=header.get("final k-1", "no").lower().startswith("y"),
        federal=federal,
        supplements=combine_state_pages(supplements),
        ptet_notices=notices,
        footnotes=footnotes,
        unread=unread,
        pages=pages_out,
        conflicts=conflicts,
    )
