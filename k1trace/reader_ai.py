"""Layer 1, with a model: Claude reads a K-1 PDF.

The model does the part patterns cannot: look at the pages, work out which
page belongs to which state, tell income from tax paid from credits, and read
what a footnote means. It returns structured data in which every amount
carries the page it was on and the words next to it.

Nothing the model returns is trusted. Its output becomes the same `Packet` the
text reader produces, so the planner decides where each number goes and the
checks compare the result against what was read. If the model misreads or
misplaces something, the checks are what catch it.

Needs the `anthropic` package and credentials (ANTHROPIC_API_KEY, or a sign-in
from `ant auth login`). The rest of k1trace runs without either.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .model import Citation, Cited, Packet, PtetNotice, StateSupplement
from .packet import combine_state_pages

MODEL = "claude-opus-5-5"
ENV_FILES = [Path(__file__).resolve().parent.parent / ".env", Path.home() / "k1trace.env"]

INCOME_CLASSES = ["business", "interest", "dividends", "net gain on property",
                  "rents and royalties", "other"]


def _nullable(t: str) -> Dict[str, Any]:
    return {"type": [t, "null"]}


def _amount(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    props = {"amount": {"type": "integer"}, "quote": {"type": "string"}}
    props.update(extra or {})
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


_OPT_AMOUNT = {"anyOf": [_amount(), {"type": "null"}]}

SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["entity_name", "ein", "form_type", "tax_year", "owner_name", "owner_state",
                 "final_k1", "federal_page", "federal_boxes", "state_pages",
                 "ptet_statements", "other_notes", "unreadable"],
    "properties": {
        "entity_name": {"type": "string"},
        "ein": {"type": "string"},
        "form_type": {"type": "string", "enum": ["1065", "1120S"]},
        "tax_year": {"type": "integer"},
        "owner_name": {"type": "string"},
        "owner_state": _nullable("string"),
        "final_k1": {"type": "boolean"},
        "federal_page": {"type": "integer"},
        "federal_boxes": {"type": "array", "items": _amount({
            "box": {"type": "string"}, "label": {"type": "string"}})},
        "state_pages": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["state", "form_name", "page", "basis", "income", "withholding",
                         "composite_tax", "ptet_credit", "additions", "subtractions"],
            "properties": {
                "state": {"type": "string"},
                "form_name": {"type": "string"},
                "page": {"type": "integer"},
                "basis": {"type": "string", "enum": ["resident", "nonresident", "unknown"]},
                "income": {"type": "array", "items": _amount({
                    "income_class": {"type": "string", "enum": INCOME_CLASSES}})},
                "withholding": _OPT_AMOUNT,
                "composite_tax": _OPT_AMOUNT,
                "ptet_credit": _OPT_AMOUNT,
                "additions": {"type": "array", "items": _amount({"label": {"type": "string"}})},
                "subtractions": {"type": "array", "items": _amount({"label": {"type": "string"}})},
            }}},
        "ptet_statements": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["state", "page", "quote", "share_paid", "election_date", "paid_timely"],
            "properties": {
                "state": {"type": "string"}, "page": {"type": "integer"},
                "quote": {"type": "string"}, "share_paid": _nullable("integer"),
                "election_date": _nullable("string"), "paid_timely": _nullable("boolean"),
            }}},
        "other_notes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["page", "quote"],
            "properties": {"page": {"type": "integer"}, "quote": {"type": "string"}}}},
        "unreadable": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["page", "quote"],
            "properties": {"page": {"type": "integer"}, "quote": {"type": "string"}}}},
    },
}

INSTRUCTIONS = """You are reading a Schedule K-1 packet for a tax preparer. A packet is a federal \
Schedule K-1 (Form 1065 for a partnership, Form 1120-S for an S corporation) followed by any state \
schedules and statements the business attached. Your output feeds software that decides where each \
number goes on the owner's tax returns, and a reviewer will check every number against the page, so \
accuracy and traceability matter more than completeness of interpretation.

Record what the pages say. Do not compute, net, total, or infer amounts, and do not decide where \
anything belongs on a tax return: that happens later.

Rules:
- Amounts are whole dollars as integers. Parentheses or a minus sign mean negative.
- Only report a box or line that has an amount printed in it. Empty boxes are not zeros; skip them.
- `page` is the 1-based page number in the PDF.
- `quote` is the label and amount as printed on that line, copied closely, so a reviewer can find it.
- `box` is the box identifier exactly as printed (for example "1", "4c", "9a", "19a", "16d").
- `owner_state` is the two-letter state from the owner's mailing address on the federal form, or \
null if no address is shown. It is where the form was mailed, which is usually but not always where \
the owner lives.
- A state schedule is a page for one state. `state` is its two-letter code. `form_name` is the \
schedule's name without the state name. `basis` is whether the schedule says it was issued to a \
resident or a nonresident owner; use "unknown" if it does not say.
- On a state schedule, classify each line: income earned in or sourced to that state goes in \
`income` with the closest `income_class`; tax the business withheld for the owner is `withholding`; \
tax paid on a composite or group return for the owner is `composite_tax`; a credit for pass-through \
entity tax (PTET, PTE elective tax, flow-through entity tax, BAIT) is `ptet_credit`; additions to and \
subtractions from income go in `additions` and `subtractions` with `label` copied in lowercase \
without the words "addition to income" or "subtraction from income".
- A sentence anywhere in the packet saying the business elected or paid a pass-through entity tax is \
a `ptet_statements` entry. `share_paid` is the owner's share if stated. `election_date` is the date \
of the election as YYYY-MM-DD if stated. `paid_timely` is true if it says a required payment or \
prepayment was made on time or in full, false if it says one was late, missed, short or underpaid, \
and null if it does not say.
- Any other sentence or note that carries information (special allocations, references to other \
documents, explanations) goes in `other_notes`. Boilerplate such as a "sample document" disclaimer \
can be left out.
- Anything you cannot read or cannot classify with confidence goes in `unreadable` with whatever \
text you can make out. Never guess a number. A value in `unreadable` reaches a person; a wrong \
number in the wrong field may not."""


VERIFY_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["pages"],
    "properties": {"pages": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["page", "state", "amounts"],
        "properties": {
            "page": {"type": "integer"},
            "state": _nullable("string"),
            "amounts": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["amount", "kind"],
                "properties": {"amount": {"type": "integer"},
                               "kind": {"type": "string", "enum": [
                                   "federal_box", "income", "tax_paid", "credit", "adjustment", "other"]}}}},
        }}}},
}

VERIFY_INSTRUCTIONS = """You are double-checking a scan of a Schedule K-1 packet. Go through the PDF one page at a time and list every dollar amount printed on that page. A second system will compare your list with another reading of the same pages, so list exactly what is printed.

For each page give:
- `page`: the 1-based page number.
- `state`: the two-letter code of the US state the page is a schedule for, or null if the page is the federal form or a general statement.
- `amounts`: every dollar amount on the page, as a whole-dollar integer (parentheses or a minus sign mean negative), with its `kind`:
  - "federal_box": an amount in a numbered box of the federal Schedule K-1.
  - "income": on a state schedule, income (or loss) earned in or sourced to that state.
  - "tax_paid": on a state schedule, tax withheld for the owner or paid on the owner's behalf.
  - "credit": on a state schedule, a credit allocated to the owner.
  - "adjustment": on a state schedule, an addition to or subtraction from income.
  - "other": an amount that appears in a sentence or note.

Do not list things that are not dollar amounts: years, dates, tax ID numbers, ZIP codes, box or line numbers, percentages. Do not skip an amount because it repeats one on another page. If a digit is unclear, give your best reading; do not leave the amount out."""


def load_env_file() -> None:
    """Read KEY=value lines from a local file into the environment, if present.

    Lets the key live in a file the owner created by hand (and git ignores)
    instead of in shell history or in code.
    """
    for path in ENV_FILES:
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


class ReaderError(RuntimeError):
    """A failure the screen can show to the person in one sentence."""


def extract(pdf_bytes: bytes) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Read the PDF and return (structured extraction, call info)."""
    return _call(pdf_bytes, INSTRUCTIONS, SCHEMA,
                 "Read this K-1 packet and return the structured record.")


def second_read(pdf_bytes: bytes) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """An independent pass that only lists the amounts on each page."""
    return _call(pdf_bytes, VERIFY_INSTRUCTIONS, VERIFY_SCHEMA,
                 "List every dollar amount on each page of this packet.")


def read_twice(pdf_bytes: bytes) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Run both readings at the same time. Returns (extraction, second reading, info)."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(extract, pdf_bytes), pool.submit(second_read, pdf_bytes)
        (data, info), (check, info2) = first.result(), second.result()
    info = dict(info, seconds=max(info["seconds"], info2["seconds"]),
                input_tokens=info["input_tokens"] + info2["input_tokens"],
                output_tokens=info["output_tokens"] + info2["output_tokens"], readings=2)
    return data, check, info


def _call(pdf_bytes: bytes, instructions: str, schema: Dict[str, Any],
          ask: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One structured-output request about one PDF."""
    try:
        import anthropic
    except ImportError as exc:  # optional dependency
        raise ReaderError("The AI reader needs the anthropic package: "
                          "pip install -r requirements-ai.txt") from exc
    load_env_file()
    client = anthropic.Anthropic()
    started = time.time()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium",
                           "format": {"type": "json_schema", "schema": schema}},
            system=instructions,
            messages=[{"role": "user", "content": [
                {"type": "document", "source": {
                    "type": "base64", "media_type": "application/pdf",
                    "data": base64.standard_b64encode(pdf_bytes).decode("ascii")}},
                {"type": "text", "text": ask},
            ]}],
        )
    except anthropic.AuthenticationError as exc:
        raise ReaderError("The API key was rejected. Check the key in your .env file.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise ReaderError("This API key is not allowed to use the model.") from exc
    except anthropic.RateLimitError as exc:
        raise ReaderError("Rate limited by the API. Wait a minute and try again.") from exc
    except anthropic.BadRequestError as exc:
        raise ReaderError(f"The API rejected the request: {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise ReaderError(f"The API returned an error ({exc.status_code}).") from exc
    except anthropic.APIConnectionError as exc:
        raise ReaderError("Could not reach the API. Check the internet connection.") from exc
    except Exception as exc:  # no credentials configured raises before any request
        if "api_key" in str(exc) or "auth" in str(exc).lower():
            raise ReaderError("No API key found. Put ANTHROPIC_API_KEY=... in a .env file "
                              "in the k1trace folder.") from exc
        raise

    if response.stop_reason == "refusal":
        raise ReaderError("The model declined to read this document.")
    if response.stop_reason == "max_tokens":
        raise ReaderError("The document was too long to read in one pass.")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise ReaderError("The model returned no result.")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReaderError("The model's result was not valid JSON.") from exc
    info = {"model": response.model, "seconds": round(time.time() - started, 1),
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens}
    return data, info


class _Pages:
    """Collects display lines per PDF page and hands out citations for them."""

    def __init__(self, year: int) -> None:
        self.year = year
        self.pages: Dict[int, Dict[str, Any]] = {}

    def page(self, number: int, title: str) -> Dict[str, Any]:
        number = max(1, int(number))
        if number not in self.pages:
            self.pages[number] = {"page": number, "title": title, "year": self.year, "lines": []}
        return self.pages[number]

    def add(self, number: int, title: str, display: str, quote: str) -> Citation:
        page = self.page(number, title)
        page["lines"].append(display)
        return Citation(page["page"], len(page["lines"]), page["title"], quote or display)

    def ordered(self) -> List[Dict[str, Any]]:
        return [self.pages[k] for k in sorted(self.pages)]


def _fmt(n: int) -> str:
    return f"({abs(n):,})" if n < 0 else f"{n:,}"


KIND_OF = {"withholding": "tax_paid", "composite_tax": "tax_paid", "ptet_credit": "credit"}


def cross_check(data: Dict[str, Any], second: Dict[str, Any]) -> List[Tuple[int, str]]:
    """Compare the structured reading with the independent list of amounts.

    Returns (page, sentence) for every disagreement: an amount one reading has
    on a page and the other does not, a page the two assign to different
    states, or a state-schedule line the two put in different categories.
    """
    from collections import Counter
    first: Dict[int, Counter] = {}
    kinds: Dict[Tuple[int, int], str] = {}
    states: Dict[int, str] = {}

    def note(page: int, amount: int, kind: str = "") -> None:
        first.setdefault(int(page), Counter())[int(amount)] += 1
        if kind:
            kinds[(int(page), int(amount))] = kind

    for box in data["federal_boxes"]:
        note(data.get("federal_page") or 1, box["amount"])
    for sp in data["state_pages"]:
        states[int(sp["page"])] = str(sp["state"]).upper()[:2]
        for inc in sp["income"]:
            note(sp["page"], inc["amount"], "income")
        for key, kind in KIND_OF.items():
            if sp.get(key):
                note(sp["page"], sp[key]["amount"], kind)
        for key in ("additions", "subtractions"):
            for item in sp[key]:
                note(sp["page"], item["amount"], "adjustment")
    for st in data["ptet_statements"]:
        if st["share_paid"] is not None:
            note(st["page"], st["share_paid"])

    out: List[Tuple[int, str]] = []
    seen_pages = set()
    for pg in second["pages"]:
        number = int(pg["page"])
        seen_pages.add(number)
        theirs = Counter(int(a["amount"]) for a in pg["amounts"])
        mine = first.get(number, Counter())
        for amount, n in (theirs - mine).items():
            out.append((number, f"A second reading of page {number} sees {amount:,}"
                        + (f" ({n} times)" if n > 1 else "") + ", which the first reading does not have "
                        "on that page. An amount may have been missed, misread or put on the wrong page."))
        for amount, n in (mine - theirs).items():
            out.append((number, f"The first reading has {amount:,} on page {number}, but a second "
                        "reading of that page does not see it. It may have been misread."))
        want_state = (pg["state"] or "").upper()[:2]
        if number in states and want_state and want_state != states[number]:
            out.append((number, f"The first reading treats page {number} as a {states[number]} "
                        f"schedule; a second reading says it is {want_state}."))
        for a in pg["amounts"]:
            kind = kinds.get((number, int(a["amount"])))
            if (kind and a["kind"] in ("income", "tax_paid", "credit", "adjustment")
                    and a["kind"] != kind and theirs[int(a["amount"])] == 1 and mine[int(a["amount"])] == 1):
                out.append((number, f"The two readings disagree about {int(a['amount']):,} on page "
                            f"{number}: one calls it {kind.replace('_', ' ')}, the other "
                            f"{a['kind'].replace('_', ' ')}."))
    for number, mine in first.items():
        if number not in seen_pages and mine:
            out.append((number, f"The first reading took amounts from page {number}, which the "
                        "second reading found no amounts on."))
    return out


def packet_from_extraction(data: Dict[str, Any], packet_id: str = "upload",
                           second: Optional[Dict[str, Any]] = None) -> Packet:
    """Turn the model's record into the Packet the planner and checks use.

    This is also where the model's output is validated. Anything malformed is
    moved to `unread`, which the checks turn into a reviewer flag.
    """
    year = int(data["tax_year"])
    form = data["form_type"]
    pages = _Pages(year)
    unread: List[Citation] = []
    fed_title = f"Schedule K-1 (Form {'1120-S' if form == '1120S' else '1065'})"
    fed_page = int(data.get("federal_page") or 1)
    owner_word = "Shareholder" if form == "1120S" else "Partner"
    for line in (f"Entity: {data['entity_name']}", f"EIN: {data['ein']}",
                 f"{owner_word}: {data['owner_name']}",
                 f"Final K-1: {'Yes' if data['final_k1'] else 'No'}"):
        pages.add(fed_page, fed_title, line, line)

    federal: Dict[str, Cited] = {}
    for item in data["federal_boxes"]:
        box = str(item["box"]).strip().lower().replace("box", "").strip()
        display = f"Box {box} | {item['label']} | {_fmt(item['amount'])}"
        cite = pages.add(fed_page, fed_title, display, item["quote"])
        if not box or box in federal:
            unread.append(cite)  # a duplicate or nameless box needs a person
        else:
            federal[box] = Cited(int(item["amount"]), cite)

    supplements: List[StateSupplement] = []
    for sp in data["state_pages"]:
        st = str(sp["state"]).strip().upper()[:2]
        title = f"{st} {sp['form_name']}".strip()
        number = int(sp["page"])
        supp = StateSupplement(st, title, number, sp["basis"])
        pages.add(number, title, f"Basis: {sp['basis']}", f"Issued to: {sp['basis']}")
        for inc in sp["income"]:
            cls = inc["income_class"]
            cite = pages.add(number, title, f"Income | {cls} | {_fmt(inc['amount'])}", inc["quote"])
            if cls in supp.sourced_income:
                unread.append(cite)
            else:
                supp.sourced_income[cls] = Cited(int(inc["amount"]), cite)
        for key, label in (("withholding", "Withholding"), ("composite_tax", "Composite tax"),
                           ("ptet_credit", "PTET credit")):
            item = sp.get(key)
            if item:
                cite = pages.add(number, title, f"{label} | {_fmt(item['amount'])}", item["quote"])
                setattr(supp, key, Cited(int(item["amount"]), cite))
        for key, word, target in (("additions", "Addition", supp.additions),
                                  ("subtractions", "Subtraction", supp.subtractions)):
            for item in sp[key]:
                lab = str(item["label"]).strip().lower()
                cite = pages.add(number, title, f"{word} | {lab} | {_fmt(item['amount'])}",
                                 item["quote"])
                if lab in target:
                    unread.append(cite)  # same label twice: neither may be lost
                else:
                    target[lab] = Cited(int(item["amount"]), cite)
        supplements.append(supp)

    notices: List[PtetNotice] = []
    for st_ in data["ptet_statements"]:
        number = int(st_["page"])
        title = pages.pages.get(number, {}).get("title") or "Statement: supplemental information"
        cite = pages.add(number, title, st_["quote"], st_["quote"])
        share = Cited(int(st_["share_paid"]), cite) if st_["share_paid"] is not None else None
        notices.append(PtetNotice(str(st_["state"]).upper()[:2], year, share,
                                  st_["election_date"], st_["paid_timely"], cite))

    footnotes: List[Citation] = []
    for note in data["other_notes"]:
        number = int(note["page"])
        title = pages.pages.get(number, {}).get("title") or "Statement: supplemental information"
        footnotes.append(pages.add(number, title, note["quote"], note["quote"]))
    for bad in data["unreadable"]:
        number = int(bad["page"])
        title = pages.pages.get(number, {}).get("title") or "Statement: supplemental information"
        unread.append(pages.add(number, title, bad["quote"], bad["quote"]))

    disputes: List[Citation] = []
    if second is not None:
        for number, sentence in cross_check(data, second):
            title = pages.pages.get(number, {}).get("title") or f"Page {number}"
            disputes.append(Citation(number, 0, title, sentence))

    return Packet(
        disputes=disputes,
        packet_id=packet_id, entity_name=data["entity_name"], ein=data["ein"],
        entity_type=form, tax_year=year, partner_name=data["owner_name"],
        final_k1=bool(data["final_k1"]), federal=federal,
        supplements=combine_state_pages(supplements),
        ptet_notices=notices, footnotes=footnotes, unread=unread, pages=pages.ordered())


def read_pdf(path: Path, packet_id: Optional[str] = None) -> Tuple[Packet, Dict[str, Any], Dict[str, Any]]:
    """Read a K-1 PDF with Claude. Returns (packet, raw extraction, call info)."""
    data, second, info = read_twice(Path(path).read_bytes())
    return packet_from_extraction(data, packet_id or Path(path).stem, second), data, info
