import copy
import json
import tempfile
import unittest
from pathlib import Path

from k1trace.checks import blocking, run_checks
from k1trace.corrections import diff, save_regression_case
from k1trace.evaluate import CASES_DIR, load_case, load_cases, mutation_test, run
from k1trace.model import ClientContext, Draft, PriorYearItem
from k1trace.packet import parse_money, read_packet
from k1trace.plan import load_rules, make_plan, ptet_active
from k1trace.populate import populate, populate_naive

RULES = load_rules()


def packet(body: str, form: str = "1065", year: int = 2025):
    head = (f"=== PAGE 1 | Schedule K-1 (Form {form}) | {year} ===\n"
            "Entity: Test Entity LP\nEIN: 00-0000001\nPartner: Test Person\n"
            "Final K-1: No\nBox 1 | Ordinary business income (loss) | 10,000\n")
    return read_packet(head + body, "t")


def codes(draft):
    return {f.code for f in draft.flags}


class Money(unittest.TestCase):
    def test_plain_and_commas(self):
        self.assertEqual(parse_money("84,278"), 84278)
        self.assertEqual(parse_money("$1,200"), 1200)

    def test_negative_forms(self):
        self.assertEqual(parse_money("(12,400)"), -12400)
        self.assertEqual(parse_money("-300"), -300)

    def test_rejects_text(self):
        with self.assertRaises(ValueError):
            parse_money("see statement")


class Reader(unittest.TestCase):
    def test_header_and_boxes(self):
        p = packet("Box 5 | Interest income | 250\n")
        self.assertEqual((p.entity_name, p.ein, p.entity_type, p.tax_year),
                         ("Test Entity LP", "00-0000001", "1065", 2025))
        self.assertEqual(p.federal["5"].amount, 250)
        self.assertEqual(p.federal["5"].cite.line, 6)

    def test_s_corp_detected(self):
        self.assertEqual(packet("", form="1120-S").entity_type, "1120S")

    def test_state_supplement(self):
        p = packet("=== PAGE 2 | PA Schedule NRK-1 | 2025 ===\nBasis: nonresident\n"
                   "Income | business | 10,000\nWithholding | 307\n")
        s = p.supplements[0]
        self.assertEqual((s.state, s.form_basis), ("PA", "nonresident"))
        self.assertEqual(s.sourced_income["business"].amount, 10000)
        self.assertEqual(s.withholding.cite.page, 2)

    def test_ptet_sentence_in_footnote(self):
        p = packet("=== PAGE 2 | Footnotes | 2025 ===\nThe partnership elected the "
                   "Michigan flow-through entity tax on 2026-09-10 for tax year 2025. "
                   "Partner share of FTE tax paid: 3,570\n")
        n = p.ptet_notices[0]
        self.assertEqual((n.state, n.election_date, n.partner_share_paid.amount),
                         ("MI", "2026-09-10", 3570))

    def test_timeliness_words(self):
        late = packet("=== PAGE 2 | Footnotes | 2025 ===\nCalifornia PTE elective tax: "
                      "the June 15 prepayment was underpaid. Partner share 900\n")
        ok = packet("=== PAGE 2 | Footnotes | 2025 ===\nCalifornia PTE elective tax "
                    "was paid timely. Partner share 900\n")
        self.assertIs(late.ptet_notices[0].paid_timely, False)
        self.assertIs(ok.ptet_notices[0].paid_timely, True)

    def test_late_inside_another_word_is_not_late(self):
        p = packet("=== PAGE 2 | Footnotes | 2025 ===\nNew York PTET allocated to the "
                   "partner: 500\n")
        self.assertIsNone(p.ptet_notices[0].paid_timely)

    def test_unreadable_line_is_kept(self):
        p = packet("=== PAGE 2 | IL Schedule K-1-P | 2025 ===\nBasis: nonresident\n"
                   "See agreement section 4.2\n")
        self.assertEqual(len(p.unread), 1)

    def test_packet_without_federal_page_fails(self):
        with self.assertRaises(ValueError):
            read_packet("=== PAGE 1 | PA Schedule NRK-1 | 2025 ===\nBasis: nonresident\n")


class Rules(unittest.TestCase):
    def test_every_state_has_sources_with_levels(self):
        for code, rule in RULES.items():
            if code.startswith("_"):
                continue
            for key, src in rule["sources"].items():
                self.assertIn(src["level"], ("read", "snippet", "unverified"), (code, key))
                if src["level"] != "unverified":
                    self.assertTrue(src["url"].startswith("https://"), (code, key))

    def test_ptet_year_ranges(self):
        self.assertFalse(ptet_active(RULES["PA"], 2025))
        self.assertTrue(ptet_active(RULES["CA"], 2030))
        self.assertFalse(ptet_active(RULES["CA"], 2031))
        self.assertTrue(ptet_active(RULES["MN"], 2026))
        self.assertFalse(ptet_active(RULES["MN"], 2028))


class Planning(unittest.TestCase):
    SUPP = ("=== PAGE 2 | PA Schedule NRK-1 | 2025 ===\nBasis: nonresident\n"
            "Income | business | 10,000\nWithholding | 307\n")

    def test_nonresident_path(self):
        plan = make_plan(packet(self.SUPP), ClientContext("MI"), RULES)
        self.assertIn("nonresident_state_grid", plan.decisions_for("PA"))
        self.assertIn("other_state_tax_credit", plan.decisions_for("MI"))

    def test_resident_path_and_basis_conflict(self):
        plan = make_plan(packet(self.SUPP), ClientContext("PA"), RULES)
        self.assertIn("resident_state_adjustments", plan.decisions_for("PA"))
        self.assertIn("basis_conflict", plan.decisions_for("PA"))
        self.assertNotIn("nonresident_state_grid", plan.decisions_for("PA"))

    def test_unknown_state_is_not_routed(self):
        p = packet("=== PAGE 2 | PA Schedule NRK-1 | 2025 ===\nBasis: nonresident\n"
                   "Income | business | 10,000\n")
        rules = {k: v for k, v in RULES.items() if k != "PA"}
        draft = populate(p, ClientContext("MI"), rules=rules)
        self.assertIn("PLAN_STATE_NOT_IN_RULES", codes(draft))
        self.assertFalse([e for e in draft.entries if e.state == "PA"])

    def test_california_prepayment_by_year(self):
        body = ("=== PAGE 2 | CA Schedule K-1 (568) | {y} ===\nBasis: nonresident\n"
                "Income | business | 10,000\nPTET credit | 930\n"
                "=== PAGE 3 | Statement | {y} ===\nCalifornia PTE elective tax: the "
                "June 15 prepayment was underpaid. Partner share 930\n")
        d25 = make_plan(packet(body.format(y=2025), year=2025), ClientContext("MI"), RULES)
        d26 = make_plan(packet(body.format(y=2026), year=2026), ClientContext("MI"), RULES)
        self.assertIn("ptet_election_may_be_invalid", d25.decisions_for("CA"))
        self.assertIn("ptet_credit_reduced", d26.decisions_for("CA"))

    def test_prior_year_baseline(self):
        ctx = ClientContext("MI", prior_year=[PriorYearItem(
            "00-0000001", 2024, {"1": 100000}, {"PA": 5000, "NY": 1}, ["NY"])])
        draft = populate(packet(self.SUPP), ctx, rules=RULES)
        got = codes(draft)
        self.assertIn("PLAN_STATE_DROPPED_SINCE_PRIOR_YEAR", got)   # NY
        self.assertIn("PLAN_PTET_DROPPED_SINCE_PRIOR_YEAR", got)
        self.assertIn("PRIOR_YEAR_VARIANCE", got)                   # 100,000 -> 10,000


class Checks(unittest.TestCase):
    def setUp(self):
        self.case = load_case(CASES_DIR / "12_five_states")
        self.good = populate(self.case.packet, self.case.ctx, rules=RULES)

    def recheck(self, entries):
        d = Draft("x", "test", self.good.plan, entries, [])
        return {f.code for f in blocking(run_checks(self.case.packet, self.case.ctx, d, RULES))}

    def test_correct_draft_has_no_errors(self):
        self.assertEqual(blocking(self.good.flags), [])

    def test_dropped_state_income_is_an_error(self):
        entries = [e for e in self.good.entries if e.key() != "STATE_AMOUNTS|IL|state_use_amount:business"]
        self.assertIn("STATE_INCOME_OMITTED", self.recheck(entries))

    def test_state_amount_on_federal_line_breaks_tie_out(self):
        entries = copy.deepcopy(self.good.entries)
        e = next(x for x in entries if x.state == "PA" and x.field.endswith("business"))
        e.worksheet, e.state, e.field = "FED_K1_1065", "US", "ordinary_business_income"
        self.assertIn("FED_TIE_OUT", self.recheck(entries))

    def test_credit_entered_as_withholding(self):
        entries = copy.deepcopy(self.good.entries)
        next(x for x in entries if x.field == "ptet_credit").field = "state_tax_withheld"
        self.assertIn("PTET_MISROUTED", self.recheck(entries))

    def test_altered_amount(self):
        entries = copy.deepcopy(self.good.entries)
        next(x for x in entries if x.field == "composite_tax_paid").amount += 1
        self.assertIn("AMOUNT_ALTERED", self.recheck(entries))

    def test_wrong_state(self):
        entries = copy.deepcopy(self.good.entries)
        next(x for x in entries if x.field == "composite_tax_paid").state = "IL"
        self.assertIn("STATE_MISMATCH", self.recheck(entries))

    def test_same_line_used_twice(self):
        entries = copy.deepcopy(self.good.entries)
        entries.append(copy.deepcopy(next(x for x in entries if x.field == "ptet_credit")))
        self.assertIn("SOURCE_USED_TWICE", self.recheck(entries))


class Routers(unittest.TestCase):
    def test_naive_reproduces_the_1065_failure(self):
        c = load_case(CASES_DIR / "01_pa_nonresident_1065")
        got = populate_naive(c.packet, c.ctx, rules=RULES).as_map()
        self.assertEqual(got["FED_K1_1065|US|ordinary_business_income"], 2 * 84310)
        self.assertNotIn("STATE_AMOUNTS|PA|state_use_amount:business", got)

    def test_naive_reproduces_the_1120s_failure(self):
        c = load_case(CASES_DIR / "02_pa_nonresident_1120s")
        got = populate_naive(c.packet, c.ctx, rules=RULES).as_map()
        self.assertEqual(got["STATE_AMOUNTS|PA|state_tax_withheld"], 1900)
        self.assertNotIn("STATE_AMOUNTS|PA|state_use_amount:business", got)

    def test_pa_classes_stay_separate(self):
        c = load_case(CASES_DIR / "03_pa_income_classes")
        got = populate(c.packet, c.ctx, rules=RULES).as_map()
        self.assertEqual(got["STATE_AMOUNTS|PA|state_use_amount:business"], -12400)
        self.assertEqual(got["STATE_AMOUNTS|PA|state_use_amount:net gain on property"], 30000)

    def test_every_entry_has_a_source_and_a_reason(self):
        for c in load_cases():
            for e in populate(c.packet, c.ctx, rules=RULES).entries:
                self.assertTrue(e.cites and e.why and e.rule_ids, (c.name, e.key()))

    def test_unavailable_ptet_never_becomes_a_credit(self):
        c = load_case(CASES_DIR / "11_pa_ptet_claimed")
        d = populate(c.packet, c.ctx, rules=RULES)
        self.assertFalse([e for e in d.entries if e.field.startswith("ptet")])
        self.assertIn("PLAN_PTET_NOT_AVAILABLE", codes(d))


class Corrections(unittest.TestCase):
    def test_wrong_location(self):
        out = diff({"A|US|x": 100}, {"B|PA|y": 100})
        self.assertEqual([c.pattern for c in out], ["wrong_location"])

    def test_duplicate_inside_a_field(self):
        out = diff({"F|US|box1": 200, "G|PA|inc": 100}, {"F|US|box1": 100, "G|PA|inc": 100})
        self.assertEqual([c.pattern for c in out], ["duplicate_record"])

    def test_missing_and_wrong_amount(self):
        out = diff({"A|US|x": 5}, {"A|US|x": 7, "B|PA|y": 9})
        self.assertEqual(sorted(c.pattern for c in out), ["missing_record", "wrong_amount"])

    def test_merge_and_granularity(self):
        merged = diff({"G|PA|all": 30}, {"G|PA|a": 10, "G|PA|b": 20})
        split = diff({"G|PA|a": 10, "G|PA|b": 20}, {"G|PA|all": 30})
        self.assertEqual(merged[0].pattern, "wrong_merge")
        self.assertEqual(split[0].pattern, "wrong_granularity")

    def test_no_differences(self):
        self.assertEqual(diff({"A|US|x": 1}, {"A|US|x": 1}), [])

    def test_saved_case_is_unapproved_and_loads(self):
        c = load_case(CASES_DIR / "01_pa_nonresident_1065")
        naive = populate_naive(c.packet, c.ctx, rules=RULES).as_map()
        with tempfile.TemporaryDirectory() as tmp:
            path = save_regression_case(Path(tmp) / "r1", c.packet_text,
                                        {"resident_state": "MI"}, c.expected,
                                        diff(naive, c.expected), "regression")
            body = json.loads(path.read_text())
            self.assertFalse(body["approved"])
            self.assertTrue(body["corrections"])
            self.assertEqual(load_case(Path(tmp) / "r1").expected, c.expected)


class EndToEnd(unittest.TestCase):
    def test_planned_router_matches_every_hand_worked_case(self):
        result = run()
        s = result["summary"]
        self.assertEqual(s["planned_exact_cases"], s["cases"])
        self.assertEqual(s["false_alarms_on_correct_drafts"], 0)
        self.assertEqual(s["judgment_flags_raised"], s["judgment_flags_expected"])

    def test_every_wrong_naive_draft_is_at_least_warned(self):
        self.assertEqual(run()["summary"]["naive_wrong_missed"], 0)

    def test_mutations_are_never_missed(self):
        self.assertEqual(mutation_test()["total"]["missed"], 0)


if __name__ == "__main__":
    unittest.main()
