# k1trace

Drop in a K-1 PDF. Claude reads it, a planner decides where every number goes on the owner's tax returns, and a set of checks audits the AI's work. Every number on the result traces back to the page it came from, the rule that put it there, and the official source for that rule.

**Try it in your browser: [milgupta.github.io/k1trace](https://milgupta.github.io/k1trace/)** (replays Claude's saved readings of 18 photocopied sample forms; no install, no key).

I built this after reading Accrual's post on [K-1 processing](https://accrual.com/insights/k-1-processing). The post argues that K-1s are "a comprehension problem", that the hard part is state routing, and that most tools collapse three layers (document understanding, planning, worksheet population) into one. It describes two real failures, both caused by defaulting to the resident path:

1. A partnership K-1 with Pennsylvania-sourced income for a nonresident, where the amount was entered on the federal lines instead of the state grid.
2. An S corporation K-1 where the withholding was captured and the state-sourced income was left out entirely.

I wanted to see how far I could get on that exact problem , and whether a reviewer check could catch both failures without knowing the right answer.

This is an independent student project on synthetic packets. It is not affiliated with Accrual, it has never seen a real return, and I am not a CPA. See [Limits](#limits).

## What it does

```
K-1 PDF ──► 1. read (Claude, twice) ──► 2. plan ──► 3. populate ──► checks ──► review screen
            reader_ai.py                plan.py     populate.py     checks.py
            every amount keeps          decisions   fields with     compares the two readings,
            its page and the            before any  citations and   then source vs destination,
            words next to it            field is    rule ids        with no answer key
                                        filled
                                           ▲
                              rules/states.json (8 states, each rule with a source URL)
                              client context (home state, moves, last year's return)
```

- **Read.** Claude (`claude-opus-5-5`) looks at the PDF pages and returns a structured record: every filled box on the federal form, every line on each state schedule sorted into income, tax paid, credits and adjustments, and what the footnotes say. Each amount comes back with its page number and the text beside it. Anything it cannot read goes to a person, never into a number.
- **Read again.** A second, independent pass lists every dollar amount on every page and nothing else. The two readings are compared. A number one saw and the other did not, a page they assign to different states, or a line one calls income and the other calls tax paid, blocks the draft.
- **Plan.** Before any field is filled, deterministic code decides per state: resident or nonresident, state return or home-state adjustments, whether a pass-through entity tax is valid for this year, and what changed since last year. The plan is a list of plain sentences a reviewer can read.
- **Populate.** Follows the plan. It makes no decisions of its own. The target is a small stand-in for a tax engine's K-1 input screens. It is not any vendor's schema, but it keeps the two things that make real ones hard: the 1065 and 1120S worksheets name the same concept differently, and state amounts live in a separate grid.
- **Checks.** Source-versus-destination checks that do not know how a draft was made: federal tie-out, state income reaching the right return, credits staying in credit fields, citation integrity, one source line per field, and coverage of every amount read.
- **Corrections.** Diffs a draft against the filed worksheet, names each correction (wrong location, duplicate, missing, wrong merge, wrong granularity, wrong amount) and saves it as an unapproved regression case. This follows the loop in Accrual's "Compounding returns" post.

The model never decides where a number goes and never does arithmetic. It reads. Everything after that is code a CPA can inspect.

## Try it

The planner, checks and all 18 examples run with Python 3.9+ and no dependencies:

```bash
python3 -m k1trace evaluate
```

```bash
python3 -m k1trace serve
```

Open http://127.0.0.1:8766. The screen is written for someone who has never seen a K-1: it shows the form that came in, where each number goes, and what a person should look at. Click a row to see the line it came from and the state's own rule. Switch to "Without planning" to watch the two failures from the post happen and get caught.

To have Claude read PDFs, install the SDK and sign in (or set `ANTHROPIC_API_KEY`):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-ai.txt
```

```bash
.venv/bin/python -m k1trace serve
```

Then drop a K-1 PDF on the page, or pick one of the 18 bundled samples and press "Read this sample with Claude". Each sample exists as a typed PDF (`samples/`) and as a tilted, blurred, image-only photocopy (`samples/scans/`). From the command line: `.venv/bin/python -m k1trace read samples/scans/12_five_states.pdf`.

Claude's readings of the bundled samples are saved in `samples/readings/`, so `ai-eval` and `ai-mutate` run offline and cost nothing. Delete a file there to have that sample read again.

Tests: `python3 -m unittest discover -s tests` (73 tests, none of which call the API).

## Results

### With Claude reading the PDFs

```
Typed PDFs:        18/18 worksheets exactly right (69/69 fields), 24/24 judgment flags raised
Photocopied PDFs:  18/18 worksheets exactly right (69/69 fields), 24/24 judgment flags raised
Owner's home state read from the mailing address: 18/18 on both
Median time per PDF: about 4 seconds for both readings together
False alarms from comparing the two readings: 0 across all 36
```

The model made no mistakes on these samples, which says more about the samples than the model: they are clean forms I drew myself. So I manufactured the mistakes. `ai-mutate` takes each of Claude's saved readings and corrupts it in seven ways a model plausibly errs, then counts what gets caught:

```
                                        checks only        checks + second reading
error injected into the reading       tried  caught        caught
state_income_as_federal_box              15      3            15
credit_as_withholding                     7      6             6
income_and_tax_swapped                    6      0             6
same_line_reported_twice                 18     18            18
amount_misread                           18      0            18
state_page_dropped                       15      5            15
wrong_state_on_page                      15     14            15
total                                    94     46            93
```

This was the most useful thing I learned. My checks compare the worksheet with the model's own reading, so when the reading itself is wrong (a misread digit, a dropped page) they see nothing: 0 of 18 misread amounts caught. Routing mistakes are checkable from inside; reading mistakes are not. The only way to catch those is to go back to the page, which is what the second reading does. With it, 93 of 94 are caught.

Two caveats. The corruptions are applied to the first reading only, so this measures whether a disagreement is detected, not how often two passes of the same model would share a mistake on a hard scan. And the one miss is real: a credit recorded as tax withheld on a page with no other tax line looks the same to both passes.

### The planner and checks on their own

Eighteen hand-written packets, 69 expected fields. I typed the expected worksheets by hand in the case files. They are not produced by the router.

```
Planned router: 18/18 cases exact, 69/69 fields right
Naive router:   2/18 cases exact, 24/69 fields right
Wrong naive drafts: 16. Blocked by an error flag: 15. Warning only: 1. Missed: 0
False alarms (error flag on a correct draft): 0
Judgment flags raised where a case expects one: 24/24
```

Read those numbers with care. I wrote the cases and the router, so 18 of 18 mostly shows the two agree. The naive router only makes the mistakes I gave it, which are the two from the post plus treating a PTET credit as withholding.

The mutation test is the harder one. It takes every field of every correct draft, damages it in six ways, and re-runs the checks with no knowledge of what changed:

```
damage applied to a correct draft     tried  error  warn  missed
drop_field                               69     51    18       0
change_amount                            69     69     0       0
move_to_federal_line                     32     32     0       0
move_to_other_state                      37     37     0       0
credit_as_withholding                     7      7     0       0
duplicate_field                          69     69     0       0
total                                   283    265    18       0
```

The first time I ran it, 18 duplicated payments and credits passed every check. That is the same class of bug as the mortgage interest double export in the "Compounding returns" post. I added a check that one source line can feed only one field, and the 18 went to zero. The 18 warnings that remain are dropped federal or resident fields, which the coverage check reports as "amount not routed" without blocking.

## Cases

| Case | What it tests |
| --- | --- |
| 01, 02 | The two failures from the post (1065 and 1120S, Pennsylvania nonresident) |
| 03 | Pennsylvania income classes kept apart: a loss cannot offset a gain |
| 04 | Michigan flow-through entity tax elected nine months after year end |
| 05 to 08 | California elective tax: paid on time, missed in 2025, short in 2026, packet silent |
| 09 | New York PTET credit routed apart from the income, New Jersey resident |
| 10 | Maryland resident with a credit and its addback |
| 11 | A footnote claims a Pennsylvania PTET, which the rule file says does not exist |
| 12 | One K-1, five states, five different paths |
| 13 | Nonresident schedule issued to a resident, with withholding |
| 14 | A state and a PTET credit vanish compared with last year |
| 15 | A line the reader cannot interpret, and a box with no field |
| 16 | Client moved states mid-year |
| 17 | Final K-1 for an interest the client sold |
| 18 | Control: nothing unusual, both routers right, no flags |

## Design decisions

**A number never travels without its source.** `Cited` pairs each amount with a page and line. A worksheet field keeps those citations and the rule ids that put it there. Most of the checks fall out of this: if a field's amount differs from the line it cites, or a California field cites a Pennsylvania page, something is wrong, and no tax knowledge is needed to see it.

**Planning is separate from filling.** The 1120S failure in the post happened because nothing asked "is this client a nonresident here?" before fields were filled. Here `populate.py` cannot route state income anywhere unless the plan contains that decision.

**Rules are data with a source and a confidence level.** `rules/states.json` holds each state's rule next to a URL and one of three levels: `read` (I read it in the official page), `snippet` (seen only in a search excerpt of the official page) or `unverified`. An unverified rule becomes a question for a person. Whether Michigan gives a resident credit for another state's PTET is one I could not confirm, so the planner says exactly that.

**Tax years are data too.** California's missed June prepayment barred the election through 2025 and reduces the credit from 2026. Michigan allows the election after year end. Minnesota's tax was due to end after 2025, and the Minnesota Revenue page I read says it was extended through 2027, so the rule file carries it through 2027. If I have misread that page, the fix is one line of JSON with a new URL.

**Flags come in three strengths.** An error means the draft does not tie to the packet. A warning means a person has to decide something the packet cannot answer. Info is context. On the 18 correct drafts there are zero errors, so an error is worth stopping for.

**The baseline is honest about being a strawman.** `populate_naive` exists so the checks have something to catch and so the review screen can show the failure. It does not describe any product.

## Design decisions for the AI step

**The model reads; code decides.** Claude returns what is printed on the page, with page numbers and quotes. It is told not to total, net or place anything. Where a number goes is decided by the planner, from rules with sources, so the same packet always routes the same way and a CPA can see why.

**"I can't read this" is a first-class answer.** The instructions say a value in `unreadable` reaches a person, while a wrong number in the wrong field may not. The schema gives the model a place to put uncertainty so it does not have to guess.

**Structured output, validated again on arrival.** The response is constrained to a JSON schema. The converter still treats it as untrusted: a box, income class or adjustment reported twice, or a missing identifier, goes to the reviewer instead of being silently resolved.

**Reading once, planning many times.** The PDF is read when it is uploaded. Changing the owner's home state on the screen re-runs the planner and checks instantly and never calls the model again.

**Saying it twice is not paying it twice.** Packets repeat themselves. Several statements about one state's pass-through tax are read together: the same amount is entered once and cites every statement, different amounts are left for a person, and a late payment counts wherever it is mentioned. The same goes for a state schedule that runs over several pages: a total repeated on the next page counts once and cites both pages, and pages that give different amounts for one line block the draft.

**Two lines for one field are not a choice.** Short-term and long-term gains are two lines on a state schedule but one income class here, and box 11 can appear once per code. Entering only one of them understates the total, and adding them up is a guess, because the second line may be a correction. So neither is entered, the draft is blocked, and the flag shows both amounts.

**Earlier lesson, kept.** Before the model, layer 1 was pattern matching on text. The first bug my own cases found was there: the pattern matched "pass-through entity tax" but not California's "pass-through entity elective tax". That text reader still exists (`packet.py`) because it lets the planner and checks be tested exactly, with no model in the loop.

## Limits

- No real K-1 has been through this. The sample PDFs are forms I drew, with invented names and amounts. The photocopied versions are blurred and tilted by code, which is kinder than a real scanner, a fax, or handwriting.
- Both readings come from the same model. They are independent passes with different instructions, which catches slips, but a second model or a classical OCR pass would be a stronger cross-check.
- Eight states. Partnership and S corporation K-1s for individual partners only. No trusts, no tiered partnerships, no Schedule K-3.
- It routes amounts. It does not compute tax, credits, apportionment or part-year allocations. Those are flagged for a person.
- The rules were researched by me from state websites in December 2026. Several are marked `snippet` because the official page could not be fetched directly. Every rule needs review by a licensed preparer.
- The worksheet schema is invented. Mapping it to a real tax engine's fields is the real work and I have not done it.

## What I would do next

1. Measure the reader on real, redacted packets, including bad scans, and make the second reading a different model.
2. Have a CPA review `rules/states.json` and the 18 expected worksheets, then add the states they say matter most.
3. Map the worksheet to one real tax engine's K-1 input fields.
4. Extend the corrections loop so an approved correction can propose a rule change as well as a regression case.

## Layout

```
k1trace/      model, AI reader, text reader, planner, populate, checks, corrections, evaluate, server
samples/      18 sample K-1 PDFs, their photocopied versions, and Claude's saved readings
tools/        make_pdfs.py draws the samples; build_static.py builds the hosted demo
docs/         the hosted demo (generated; served by GitHub Pages)
rules/        states.json
cases/        18 packets with hand-worked answers
web/          review screen (one HTML file)
tests/        73 unit tests
```

Built by Milan Gupta.
