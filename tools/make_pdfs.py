"""Render every example as a K-1 style PDF, so the AI reader has something
real-looking to read.

The layout follows the general shape of a Schedule K-1 packet (entity block,
owner block, the grid of numbered boxes, state schedules, a notes page) but it
is my own drawing, with made-up names and numbers. Wording on the page is
deliberately different from the internal text format: the reader has to
understand the page, not match strings.

Needs Google Chrome for printing HTML to PDF:
    python3 tools/make_pdfs.py
"""
from __future__ import annotations

import html
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from k1trace.packet import STATES, read_packet  # noqa: E402

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
OUT = ROOT / "samples"

BOXES = {
    "1065": [
        ("1", "Ordinary business income (loss)"), ("2", "Net rental real estate income (loss)"),
        ("3", "Other net rental income (loss)"), ("4a", "Guaranteed payments for services"),
        ("4b", "Guaranteed payments for capital"), ("4c", "Total guaranteed payments"),
        ("5", "Interest income"), ("6a", "Ordinary dividends"), ("6b", "Qualified dividends"),
        ("6c", "Dividend equivalents"), ("7", "Royalties"), ("8", "Net short-term capital gain (loss)"),
        ("9a", "Net long-term capital gain (loss)"), ("9b", "Collectibles (28%) gain (loss)"),
        ("9c", "Unrecaptured section 1250 gain"), ("10", "Net section 1231 gain (loss)"),
        ("11", "Other income (loss)"), ("12", "Section 179 deduction"), ("13", "Other deductions"),
        ("14a", "Self-employment earnings (loss)"), ("15", "Credits"),
        ("17", "Alternative minimum tax (AMT) items"),
        ("18", "Tax-exempt income and nondeductible expenses"), ("19a", "Distributions"),
        ("20", "Other information"), ("21", "Foreign taxes paid or accrued"),
    ],
    "1120S": [
        ("1", "Ordinary business income (loss)"), ("2", "Net rental real estate income (loss)"),
        ("3", "Other net rental income (loss)"), ("4", "Interest income"),
        ("5a", "Ordinary dividends"), ("5b", "Qualified dividends"), ("6", "Royalties"),
        ("7", "Net short-term capital gain (loss)"), ("8a", "Net long-term capital gain (loss)"),
        ("8b", "Collectibles (28%) gain (loss)"), ("8c", "Unrecaptured section 1250 gain"),
        ("9", "Net section 1231 gain (loss)"), ("10", "Other income (loss)"),
        ("11", "Section 179 deduction"), ("12", "Other deductions"), ("13", "Credits"),
        ("15", "Alternative minimum tax (AMT) items"), ("16d", "Distributions"),
        ("17", "Other information"),
    ],
}
CLASS_LABEL = {
    "business": "{st}-source business income (loss) from operations",
    "net gain on property": "Net gain (loss) from the sale, exchange or disposition of property",
    "rents and royalties": "Rent and royalty income (loss)",
    "interest": "Interest income", "dividends": "Dividend income",
}
CITY = {"CA": ("San Rafael", "94901"), "IL": ("Naperville", "60540"), "MD": ("Annapolis", "21401"),
        "MI": ("Ann Arbor", "48104"), "MN": ("Duluth", "55802"), "NJ": ("Montclair", "07042"),
        "NY": ("New York", "10001"), "PA": ("Harrisburg", "17101")}

CSS = """
@page { size: Letter; margin: 0.55in; }
* { box-sizing: border-box; }
body { font: 10.5px/1.35 Helvetica, Arial, sans-serif; color: #111; margin: 0; }
.page { page-break-after: always; } .page:last-child { page-break-after: auto; }
.top { display: flex; border: 1.5px solid #111; }
.top .form { width: 30%; padding: 8px 10px; border-right: 1.5px solid #111; }
.top .form b { font-size: 17px; display: block; } .top .form span { font-size: 9px; }
.top .title { flex: 1; padding: 8px 10px; font-size: 13px; font-weight: bold; }
.top .year { width: 16%; padding: 6px 10px; border-left: 1.5px solid #111; font-size: 22px; font-weight: bold; text-align: center; }
.chk { font-size: 10px; font-weight: normal; margin-top: 4px; } .chk i { font-style: normal; margin-right: 14px; }
.cols { display: flex; gap: 10px; margin-top: 8px; }
.cols > div { flex: 1; }
.part { border: 1px solid #111; margin-bottom: 8px; }
.part h3 { margin: 0; padding: 3px 6px; font-size: 10px; background: #e6e6e6; border-bottom: 1px solid #111; }
.row { display: flex; border-bottom: 0.5px solid #999; min-height: 24px; }
.row:last-child { border-bottom: 0; }
.row .k { width: 20px; padding: 3px 4px; font-weight: bold; border-right: 0.5px solid #999; }
.row .v { flex: 1; padding: 3px 6px; } .row .v small { display: block; color: #555; font-size: 8px; }
.box { display: flex; border-bottom: 0.5px solid #999; min-height: 19px; }
.box:last-child { border-bottom: 0; }
.box .n { width: 30px; padding: 2px 4px; font-weight: bold; border-right: 0.5px solid #999; }
.box .l { flex: 1; padding: 2px 6px; font-size: 9px; }
.box .a { width: 92px; padding: 2px 6px; text-align: right; font-family: "Courier New", monospace; font-size: 11px; border-left: 0.5px solid #999; }
h1 { font-size: 15px; margin: 0 0 2px; } h2 { font-size: 11px; margin: 0 0 10px; font-weight: normal; color: #333; }
table { width: 100%; border-collapse: collapse; margin-top: 8px; }
td, th { border: 0.75px solid #333; padding: 5px 7px; text-align: left; } td.a { text-align: right; font-family: "Courier New", monospace; font-size: 11.5px; width: 120px; }
th { background: #e6e6e6; font-size: 9.5px; } td.n { width: 44px; font-weight: bold; }
.meta { display: flex; gap: 24px; margin: 8px 0; } .meta div small { display: block; color: #555; font-size: 8.5px; }
.note { margin-top: 12px; font-size: 10.5px; } .note p { margin: 0 0 8px; }
.foot { margin-top: 14px; font-size: 8px; color: #666; }
"""


def money(n: int) -> str:
    return f"({abs(n):,})" if n < 0 else f"{n:,}"


def esc(s: str) -> str:
    return html.escape(s)


def federal_page(p, home: str) -> str:
    owner = "Shareholder" if p.entity_type == "1120S" else "Partner"
    form = "1120-S" if p.entity_type == "1120S" else "1065"
    ent_state = next((s.state for s in p.supplements if s.state != home), home)
    ecity, ezip = CITY[ent_state]
    city, zipc = CITY[home]
    boxes = BOXES[p.entity_type]
    half = (len(boxes) + 1) // 2

    def col(items):
        out = []
        for num, label in items:
            cited = p.federal.get(num)
            out.append(f'<div class="box"><div class="n">{num}</div><div class="l">{esc(label)}</div>'
                       f'<div class="a">{money(cited.amount) if cited else ""}</div></div>')
        return "".join(out)

    final = "X" if p.final_k1 else "&nbsp;&nbsp;"
    return f"""
<div class="page">
 <div class="top">
  <div class="form"><b>Schedule K-1</b>(Form {form})<br><span>Department of the Treasury<br>Internal Revenue Service</span></div>
  <div class="title">{owner}'s Share of Income, Deductions, Credits, etc.
   <div class="chk"><i>[{final}] Final K-1</i><i>[&nbsp;&nbsp;] Amended K-1</i></div></div>
  <div class="year">{p.tax_year}</div>
 </div>
 <div class="cols">
  <div>
   <div class="part"><h3>Part I &nbsp; Information About the {'Corporation' if p.entity_type == '1120S' else 'Partnership'}</h3>
    <div class="row"><div class="k">A</div><div class="v"><small>Employer identification number</small>{esc(p.ein)}</div></div>
    <div class="row"><div class="k">B</div><div class="v"><small>Name, address, city, state, and ZIP code</small>{esc(p.entity_name)}<br>400 Commerce Street, Suite 210<br>{ecity}, {ent_state} {ezip}</div></div>
    <div class="row"><div class="k">C</div><div class="v"><small>IRS center where return was filed</small>e-file</div></div>
   </div>
   <div class="part"><h3>Part II &nbsp; Information About the {owner}</h3>
    <div class="row"><div class="k">E</div><div class="v"><small>{owner}'s identifying number</small>XXX-XX-0000</div></div>
    <div class="row"><div class="k">F</div><div class="v"><small>Name, address, city, state, and ZIP code</small>{esc(p.partner_name)}<br>18 Linden Court<br>{city}, {home} {zipc}</div></div>
    <div class="row"><div class="k">G</div><div class="v"><small>Type of {owner.lower()}</small>Individual</div></div>
   </div>
   <div class="foot">Sample document with invented names and amounts. Not an IRS form. Generated for k1trace.</div>
  </div>
  <div>
   <div class="part"><h3>Part III &nbsp; {owner}'s Share of Current Year Income, Deductions, Credits, and Other Items</h3>
    <div class="cols" style="margin:0;gap:0"><div style="border-right:1px solid #111">{col(boxes[:half])}</div><div>{col(boxes[half:])}</div></div>
   </div>
  </div>
 </div>
</div>"""


def state_page(p, s, extra_notes) -> str:
    name = STATES[s.state]
    who = {"resident": "Resident owner", "nonresident": "Nonresident owner"}.get(s.form_basis, "Not stated")
    rows, n = [], 1
    for cls, c in s.sourced_income.items():
        rows.append((n, CLASS_LABEL.get(cls, cls.capitalize()).format(st=name), c.amount)); n += 1
    if s.withholding:
        rows.append((n, f"{name} income tax withheld for this owner", s.withholding.amount)); n += 1
    if s.composite_tax:
        rows.append((n, "Composite income tax paid by the entity on this owner's behalf", s.composite_tax.amount)); n += 1
    if s.ptet_credit:
        rows.append((n, "Pass-through entity tax credit allocated to this owner", s.ptet_credit.amount)); n += 1
    for label, c in s.additions.items():
        rows.append((n, f"Addition to income: {label}", c.amount)); n += 1
    for label, c in s.subtractions.items():
        rows.append((n, f"Subtraction from income: {label}", c.amount)); n += 1
    trs = "".join(f'<tr><td class="n">{i}</td><td>{esc(l)}</td><td class="a">{money(a)}</td></tr>' for i, l, a in rows)
    notes = "".join(f"<p>{esc(t)}</p>" for t in extra_notes)
    return f"""
<div class="page">
 <h1>{name} &mdash; {esc(s.form.split(' ', 1)[1] if ' ' in s.form else s.form)}</h1>
 <h2>Owner's share of {name} income, adjustments and credits &middot; tax year {p.tax_year}</h2>
 <div class="meta"><div><small>Entity</small>{esc(p.entity_name)}</div><div><small>FEIN</small>{esc(p.ein)}</div>
  <div><small>Owner</small>{esc(p.partner_name)}</div><div><small>Schedule issued to</small>{who}</div></div>
 <table><tr><th>Line</th><th>Description</th><th>Amount</th></tr>{trs}</table>
 <div class="note">{notes}</div>
</div>"""


def notes_page(p, lines) -> str:
    body = "".join(f"<p>{esc(t)}</p>" for t in lines)
    return f"""
<div class="page">
 <h1>Supplemental information</h1>
 <h2>{esc(p.entity_name)} &middot; {esc(p.ein)} &middot; tax year {p.tax_year} &middot; statement for {esc(p.partner_name)}</h2>
 <div class="note">{body}</div>
</div>"""


def render_case(case_dir: Path) -> str:
    meta = json.loads((case_dir / "case.json").read_text())
    p = read_packet((case_dir / "packet.txt").read_text(), case_dir.name)
    home = meta["context"]["resident_state"]
    supp_pages = {s.page for s in p.supplements}
    by_page = {}
    for c in list(p.unread) + list(p.footnotes) + [n.cite for n in p.ptet_notices]:
        by_page.setdefault(c.page, []).append(c.text)
    parts = [federal_page(p, home)]
    for s in p.supplements:
        parts.append(state_page(p, s, by_page.get(s.page, [])))
    loose = [t for page, lines in sorted(by_page.items()) if page not in supp_pages for t in lines]
    if loose:
        parts.append(notes_page(p, loose))
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{''.join(parts)}</body></html>"


SCAN_CSS = """
body { background: #8d8d8d; }
.page { width: 8.5in; height: 11in; padding: 0.55in; margin: 0; background: #f4f2ec; overflow: hidden;
        page-break-after: auto; filter: grayscale(1) contrast(0.86) blur(0.45px); position: relative; }
.page:nth-child(odd) > * { transform: rotate(-1.1deg) translate(4px, 6px); transform-origin: 20% 10%; }
.page:nth-child(even) > * { transform: rotate(0.9deg) translate(-3px, 9px); transform-origin: 80% 10%; }
.page::after { content: ""; position: absolute; inset: 0; pointer-events: none;
  background: radial-gradient(circle at 12% 8%, rgba(0,0,0,.10), transparent 30%),
              radial-gradient(circle at 90% 96%, rgba(0,0,0,.12), transparent 35%),
              repeating-linear-gradient(0deg, rgba(0,0,0,.018) 0 1px, transparent 1px 3px); }
"""
PAGE_PX = (816, 1056)  # 8.5 x 11 inches at 96 dpi


def make_scan(tmp: str, name: str, page_html: str, dest: Path) -> None:
    """Turn a typed sample into an image-only PDF that looks photocopied.

    Chrome photographs the pages (tilted, blurred, greyed), then a second page
    made only of those photographs is printed. The result has no text layer,
    so the reader has to look at pixels, as it would with a real scan.
    """
    pages = page_html.count('class="page"')
    src = Path(tmp) / f"{name}-scan.html"
    src.write_text(page_html.replace("</style>", SCAN_CSS + "</style>", 1), encoding="utf-8")
    shot = Path(tmp) / f"{name}.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/profile",
                    "--hide-scrollbars", "--force-device-scale-factor=2",
                    f"--window-size={PAGE_PX[0]},{PAGE_PX[1] * pages}",
                    f"--screenshot={shot}", src.as_uri()], check=True, capture_output=True, timeout=90)
    divs = "".join(
        f'<div style="width:8.5in;height:11in;page-break-after:always;background:url({shot.as_uri()}) '
        f'0 -{i * 11}in / 8.5in {pages * 11}in no-repeat"></div>' for i in range(pages))
    wrap = Path(tmp) / f"{name}-wrap.html"
    wrap.write_text("<!doctype html><html><head><style>@page{size:Letter;margin:0}body{margin:0}"
                    "*{-webkit-print-color-adjust:exact;print-color-adjust:exact}</style></head>"
                    f"<body>{divs}</body></html>", encoding="utf-8")
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/profile",
                    "--no-pdf-header-footer", f"--print-to-pdf={dest}", wrap.as_uri()],
                   check=True, capture_output=True, timeout=90)


def main() -> int:
    OUT.mkdir(exist_ok=True)
    (OUT / "scans").mkdir(exist_ok=True)
    cases = sorted(d for d in (ROOT / "cases").iterdir() if (d / "case.json").exists())
    with tempfile.TemporaryDirectory() as tmp:
        for d in cases:
            src = Path(tmp) / f"{d.name}.html"
            src.write_text(render_case(d), encoding="utf-8")
            dest = OUT / f"{d.name}.pdf"
            subprocess.run([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/profile",
                            "--no-pdf-header-footer", f"--print-to-pdf={dest}", src.as_uri()],
                           check=True, capture_output=True, timeout=60)
            make_scan(tmp, d.name, src.read_text(encoding="utf-8"), OUT / "scans" / f"{d.name}.pdf")
            print("wrote", dest.relative_to(ROOT), "and its scan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
