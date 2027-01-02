"""The same thing said twice in one packet: nothing may be lost or counted twice."""
import json
import unittest

from k1trace.checks import blocking
from k1trace.model import ClientContext
from k1trace.populate import populate
from k1trace.reader_ai import packet_from_extraction

from tests.test_reader_ai import GOOD


def extraction(year=2025, additions=(), statements=(), state="CA"):
    data = json.loads(json.dumps(GOOD))
    data["tax_year"] = year
    page = data["state_pages"][0]
    page.update(state=state, form_name="Schedule K-1", withholding=None)
    page["additions"] = [{"label": lab, "amount": n, "quote": f"{lab} {n:,}"} for lab, n in additions]
    data["ptet_statements"] = [
        {"state": state, "page": 3, "quote": f"statement {i}", "share_paid": share,
         "election_date": date, "paid_timely": timely}
        for i, (share, date, timely) in enumerate(statements, 1)]
    return data


def draft_of(data):
    return populate(packet_from_extraction(data), ClientContext("NV"))


def codes(draft):
    return [f.code for f in draft.flags]


class RepeatedAdjustment(unittest.TestCase):
    KEY = "STATE_AMOUNTS|CA|addition:state taxes"

    def test_different_amounts_for_one_label_block_the_draft(self):
        draft = draft_of(extraction(additions=[("state taxes", 1200), ("state taxes", 800)]))
        self.assertNotIn(self.KEY, draft.as_map())
        flag, = blocking(draft.flags)
        self.assertEqual(flag.code, "SAME_FIELD_TWICE")
        self.assertEqual([c.text for c in flag.cites], ["state taxes 1,200", "state taxes 800"])

    def test_the_same_amount_again_is_entered_once_and_pointed_out(self):
        draft = draft_of(extraction(additions=[("state taxes", 800), ("state taxes", 800)]))
        self.assertEqual(draft.as_map()[self.KEY], 800)
        self.assertEqual(blocking(draft.flags), [])
        self.assertIn("LINE_NOT_UNDERSTOOD", codes(draft))


class SeveralPtetStatements(unittest.TestCase):
    KEY = "STATE_AMOUNTS|CA|ptet_paid_pending_confirmation"

    def test_the_same_payment_stated_twice_is_counted_once(self):
        draft = draft_of(extraction(statements=[(5000, None, True), (5000, None, True)]))
        self.assertEqual(draft.as_map()[self.KEY], 5000)
        entry = next(e for e in draft.entries if e.key() == self.KEY)
        self.assertEqual([c.text for c in entry.cites], ["statement 1", "statement 2"])
        self.assertEqual(blocking(draft.flags), [])
        self.assertNotIn("AMOUNT_NOT_ROUTED", codes(draft))

    def test_different_amounts_are_not_chosen_between(self):
        draft = draft_of(extraction(statements=[(5000, None, True), (3000, None, True)]))
        self.assertNotIn(self.KEY, draft.as_map())
        self.assertIn("PLAN_PTET_STATEMENTS_CONFLICT", codes(draft))
        self.assertEqual(codes(draft).count("AMOUNT_NOT_ROUTED"), 2)

    def test_a_late_payment_counts_wherever_it_is_mentioned(self):
        late, silent = (None, None, False), (5000, "2025-05-01", None)
        for statements in ([late, silent], [silent, late]):
            found = codes(draft_of(extraction(statements=statements)))
            self.assertIn("PLAN_PTET_ELECTION_MAY_BE_INVALID", found)
            self.assertNotIn("PLAN_PTET_TIMELINESS_UNKNOWN", found)
            self.assertNotIn("PLAN_PTET_AMOUNT_MISSING", found)


if __name__ == "__main__":
    unittest.main()
