"""Data model shared by every layer.

The one rule that shapes this file: a number never travels without the place it
came from. Every amount read from a packet is a `Cited` value, and every field
written to a worksheet keeps the citations and rule ids that put it there.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Citation:
    """Where a value was read: a page of the packet and a line on that page."""
    page: int
    line: int
    page_title: str
    text: str

    def short(self) -> str:
        return f"p{self.page} l{self.line}"


@dataclass(frozen=True)
class Cited:
    """An amount in whole dollars plus the line it was read from."""
    amount: int
    cite: Citation
    also: Tuple[Citation, ...] = ()   # other pages that state the same amount

    @property
    def cites(self) -> List[Citation]:
        return [self.cite, *self.also]


@dataclass
class PageConflict:
    """A schedule gives different amounts for one line, on one page or several."""
    item: str                         # "business income", "withholding", "box 11", ...
    amounts: List[Cited]

    @property
    def one_page(self) -> bool:
        return len({c.cite.page for c in self.amounts}) == 1

    @property
    def is_income(self) -> bool:
        return (self.item.endswith(" income")
                and not self.item.startswith(("addition ", "subtraction ")))


@dataclass
class StateSupplement:
    """One state's K-1 equivalent inside the packet (for example PA NRK-1)."""
    state: str
    form: str
    page: int
    # "resident", "nonresident", "unknown", or "mixed" when the state's pages
    # differ: what the form itself says about the partner, which can disagree
    # with what the client told the firm.
    form_basis: str
    sourced_income: Dict[str, Cited] = field(default_factory=dict)
    withholding: Optional[Cited] = None
    composite_tax: Optional[Cited] = None
    ptet_credit: Optional[Cited] = None
    additions: Dict[str, Cited] = field(default_factory=dict)
    subtractions: Dict[str, Cited] = field(default_factory=dict)
    conflicts: List[PageConflict] = field(default_factory=list)

    @property
    def has_ptet_line(self) -> bool:
        """A schedule states a PTET credit, even if its pages disagree on it."""
        return self.ptet_credit is not None or any(
            c.item == "PTET credit" for c in self.conflicts)


@dataclass
class PtetNotice:
    """A statement that the entity elected and paid a pass-through entity tax."""
    state: str
    tax_year: int
    partner_share_paid: Optional[Cited]
    election_date: Optional[str]      # ISO date, if the notice gives one
    paid_timely: Optional[bool]       # None when the notice is silent
    cite: Citation


@dataclass
class Packet:
    """Everything the document-understanding layer read from one K-1 packet."""
    packet_id: str
    entity_name: str
    ein: str
    entity_type: str                  # "1065" or "1120S"
    tax_year: int
    partner_name: str
    final_k1: bool
    federal: Dict[str, Cited]         # keyed by box label, e.g. "1", "5", "13"
    supplements: List[StateSupplement]
    ptet_notices: List[PtetNotice]
    footnotes: List[Citation]
    unread: List[Citation]            # lines the reader could not interpret
    pages: List[Dict[str, Any]]       # raw pages, kept for the review screen
    # Where a second, independent reading of the same pages disagreed.
    disputes: List[Citation] = field(default_factory=list)
    # Federal boxes that appear more than once with different amounts.
    conflicts: List[PageConflict] = field(default_factory=list)


@dataclass
class PriorYearItem:
    ein: str
    tax_year: int
    federal: Dict[str, int]
    states: Dict[str, int]            # state -> total sourced income last year
    ptet_states: List[str]


@dataclass
class ClientContext:
    """What the firm knows that is not printed on the K-1."""
    resident_state: str
    moved_from: Optional[str] = None  # set when residency changed this year
    move_date: Optional[str] = None
    disposed_eins: List[str] = field(default_factory=list)
    prior_year: List[PriorYearItem] = field(default_factory=list)


@dataclass
class PlanStep:
    """One decision made before any field is filled in."""
    state: str                        # "US" for federal steps
    decision: str                     # machine-readable, e.g. "nonresident_state_grid"
    explanation: str                  # one plain sentence a reviewer can read
    rule_ids: List[str]
    cites: List[Citation]
    needs_judgment: bool = False


@dataclass
class Plan:
    packet_id: str
    resident_state: str
    steps: List[PlanStep]

    def decisions_for(self, state: str) -> List[str]:
        return [s.decision for s in self.steps if s.state == state]


@dataclass
class FieldEntry:
    """One populated worksheet field with its full trail."""
    worksheet: str                    # "FED_K1_1065", "STATE_AMOUNTS", ...
    field: str                        # field name inside that worksheet
    state: str                        # "US" or a state code
    amount: int
    cites: List[Citation]
    rule_ids: List[str]
    why: str

    def key(self) -> str:
        return f"{self.worksheet}|{self.state}|{self.field}"


@dataclass
class Flag:
    """Something a reviewer has to look at. `severity` is error, warn or info."""
    code: str
    severity: str
    state: str
    message: str
    cites: List[Citation] = field(default_factory=list)


@dataclass
class Draft:
    """The prepared worksheet for one packet, ready for review."""
    packet_id: str
    router: str
    plan: Optional[Plan]
    entries: List[FieldEntry]
    flags: List[Flag]

    def as_map(self) -> Dict[str, int]:
        """Flatten to {worksheet|state|field: amount} for comparison."""
        out: Dict[str, int] = {}
        for e in self.entries:
            out[e.key()] = out.get(e.key(), 0) + e.amount
        return out


def to_jsonable(obj: Any) -> Any:
    """Dataclasses to plain dicts, for the API and for files on disk."""
    return asdict(obj)
