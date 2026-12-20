# k1trace

A small K-1 state routing engine where every number on the worksheet can be traced back to the line of the packet it came from, the rule that put it there, and the official source for that rule.

I built this after reading Accrual's post on [K-1 processing](https://accrual.com/insights/k-1-processing). The post argues that K-1s are "a comprehension problem", that the hard part is state routing, and that most tools collapse three layers (document understanding, planning, worksheet population) into one. It describes two real failures, both caused by defaulting to the resident path:

1. A partnership K-1 with Pennsylvania-sourced income for a nonresident, where the amount was entered on the federal lines instead of the state grid.
2. An S corporation K-1 where the withholding was captured and the state-sourced income was left out entirely.

I wanted to see how far I could get on that exact problem , and whether a reviewer check could catch both failures without knowing the right answer.

This is an independent student project on synthetic packets. It is not affiliated with Accrual, it has never seen a real return, and I am not a CPA. See [Limits](#limits).

## What it does

```
packet text ──► 1. understand ──► 2. plan ──► 3. populate ──► checks ──► review screen
                (packet.py)       (plan.py)   (populate.py)   (checks.py)
                every amount      decisions    fields with     source vs
                keeps its         before any   citations and   destination,
                page and line     field is     rule ids        no answer key
                                  filled
                                     ▲
                        rules/states.json (8 states, each rule with a source URL)
                        client context (resident state, moves, last year's return)
```

- **Understand.** Reads the federal K-1, each state schedule, PTET statements and free-text footnotes. A line it cannot interpret is kept and shown to the reviewer, never dropped.
- **Plan.** Before any field is filled it decides, per state: resident or nonresident, state grid or resident adjustments, whether a PTET is valid for this year, and what changed since last year. The plan is a list of plain sentences a reviewer can read.
- **Populate.** Follows the plan. It makes no decisions of its own. The target is a small stand-in for a tax engine's K-1 input screens. It is not any vendor's schema, but it keeps the two things that make real ones hard: the 1065 and 1120S worksheets name the same concept differently, and state amounts live in a separate grid.
- **Checks.** Source-versus-destination checks that do not know how a draft was made: federal tie-out, state income reaching the grid, PTET credits staying in credit fields, citation integrity, one source line per field, and coverage of every amount read.
- **Corrections.** Diffs a draft against the filed worksheet, names each correction (wrong location, duplicate, missing, wrong merge, wrong granularity, wrong amount) and saves it as an unapproved regression case. This follows the loop in Accrual's "Compounding returns" post.

## Try it

Python 3.9 or later. No dependencies.

```bash
python3 -m k1trace evaluate
```

```bash
python3 -m k1trace explain 12_five_states
```

```bash
python3 -m k1trace serve
```

The last command opens a review screen at http://127.0.0.1:8766. The screen is written for someone who has never seen a K-1: it shows the form that came in, where each number goes, and what a person should look at. Click a row to see the line it came from and the state's own rule. Switch to "Without planning" to watch the two failures from the post happen and get caught. A checkbox at the bottom shows the technical field names.

Tests: `python3 -m unittest discover -s tests` (39 tests).

## Results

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

## Where a model belongs

Layer 1 is deterministic here so layers 2 and 3 can be tested exactly. Real packets are scans with footnotes written by a hundred different accountants, and that is a job for a vision model. The first bug my own cases found was in this layer: my pattern matched "pass-through entity tax" but not California's "pass-through entity elective tax", so a late prepayment went unnoticed. A pattern will always have that kind of hole. What I would keep is the contract: whatever reads the packet must return amounts with citations, and must return what it could not read.

## Limits

- Synthetic packets in a simplified text format. No PDFs, no OCR, no real K-1 has been through this.
- Eight states. Partnership and S corporation K-1s for individual partners only. No trusts, no tiered partnerships, no Schedule K-3.
- It routes amounts. It does not compute tax, credits, apportionment or part-year allocations. Those are flagged for a person.
- The rules were researched by me from state websites in December 2026. Several are marked `snippet` because the official page could not be fetched directly. Every rule needs review by a licensed preparer.
- The worksheet schema is invented. Mapping it to a real tax engine's fields is the real work and I have not done it.

## What I would do next

1. Put a vision model behind the layer 1 contract and measure it on real, redacted packets.
2. Have a CPA review `rules/states.json` and the 18 expected worksheets, then add the states they say matter most.
3. Map the worksheet to one real tax engine's K-1 input fields.
4. Extend the corrections loop so an approved correction can propose a rule change as well as a regression case.

## Layout

```
k1trace/      model, packet reader, planner, populate, checks, corrections, evaluate, server
rules/        states.json
cases/        18 packets with hand-worked answers
web/          review screen (one HTML file)
tests/        39 unit tests
```

Built by Milan Gupta.
