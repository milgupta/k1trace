"""One state's schedule spread over several pages is still one schedule."""
import copy
import unittest
from pathlib import Path

from k1trace.checks import blocking
from k1trace.model import ClientContext
from k1trace.packet import read_packet
from k1trace.populate import populate
from k1trace.reader_ai import packet_from_extraction

from tests.test_reader_ai import GOOD, SECOND

CASE = Path(__file__).resolve().parent.parent / "cases" / "01_pa_nonresident_1065"
INCOME = "STATE_AMOUNTS|PA|state_use_amount:business"
WITHHELD = "STATE_AMOUNTS|PA|state_tax_withheld"


def two_pages(**second_page):
    """GOOD with a second Pennsylvania page: 84,310 income and 2,588 withheld on page 2."""
    data = copy.deepcopy(GOOD)
    page = {**copy.deepcopy(data["state_pages"][0]), "page": 3, "income": [],
            "withholding": None, **second_page}
    data["state_pages"].append(page)
    return data


def income(amount, cls="business"):
    return [{"income_class": cls, "amount": amount, "quote": f"{cls} {amount:,}"}]


def tax(amount):
    return {"amount": amount, "quote": f"tax {amount:,}"}


def draft_of(data, home="MI"):
    return populate(packet_from_extraction(data), ClientContext(home))


def errors(draft):
    return [f.code for f in blocking(draft.flags)]


class StateSpreadOverPages(unittest.TestCase):
    def test_repeated_amounts_are_entered_once_and_cite_both_pages(self):
        draft = draft_of(two_pages(income=income(84310), withholding=tax(2588)))
        self.assertEqual((draft.as_map()[INCOME], draft.as_map()[WITHHELD]), (84310, 2588))
        for key in (INCOME, WITHHELD):
            entry, = [e for e in draft.entries if e.key() == key]
            self.assertEqual([c.page for c in entry.cites], [2, 3])
        self.assertEqual(errors(draft), [])
        codes = [f.code for f in draft.flags]
        self.assertNotIn("AMOUNT_NOT_ROUTED", codes)
        self.assertEqual(codes.count("PLAN_OTHER_STATE_TAX_CREDIT"), 1)

    def test_a_continuation_page_cannot_double_the_withholding(self):
        draft = draft_of(two_pages(withholding=tax(2588)))
        self.assertEqual(draft.as_map()[WITHHELD], 2588)

    def test_different_lines_are_put_together(self):
        data = two_pages(income=income(700, "interest"))
        data["state_pages"][0]["withholding"] = None
        data["state_pages"][1]["withholding"] = tax(2588)
        draft = draft_of(data)
        self.assertEqual(draft.as_map()["STATE_AMOUNTS|PA|state_use_amount:interest"], 700)
        self.assertEqual((draft.as_map()[INCOME], draft.as_map()[WITHHELD]), (84310, 2588))
        self.assertEqual(errors(draft), [])

    def test_different_amounts_block_and_neither_is_entered(self):
        draft = draft_of(two_pages(income=income(9000), withholding=tax(100)))
        self.assertNotIn(INCOME, draft.as_map())
        self.assertNotIn(WITHHELD, draft.as_map())
        self.assertEqual(errors(draft), ["STATE_PAGES_CONFLICT"] * 2)
        flag = next(f for f in draft.flags if f.code == "STATE_PAGES_CONFLICT")
        self.assertIn("business income: 84,310 (page 2) and 9,000 (page 3)", flag.message)
        self.assertEqual([c.page for c in flag.cites], [2, 3])

    def test_a_statement_does_not_settle_credits_that_conflict(self):
        data = two_pages(ptet_credit=tax(400))
        data["tax_year"] = 2025
        for page, amount in zip(data["state_pages"], (300, 400)):
            page.update(state="NY", ptet_credit=tax(amount))
        data["ptet_statements"] = [{"state": "NY", "page": 4, "quote": "NY PTET 400", "share_paid": 400,
                                    "election_date": None, "paid_timely": True}]
        draft = draft_of(data)
        self.assertEqual([k for k in draft.as_map() if "ptet" in k], [])
        self.assertIn("STATE_PAGES_CONFLICT", errors(draft))

    def test_resident_and_nonresident_pages_are_pointed_out(self):
        for home in ("MI", "PA"):
            draft = draft_of(two_pages(basis="resident", form_name="Schedule RK-1"), home)
            notes = [f.message for f in draft.flags if f.code == "PLAN_BASIS_CONFLICT"]
            self.assertEqual(len(notes), 1)
            self.assertIn("PA Schedule NRK-1 and PA Schedule RK-1", notes[0])

    def test_text_packets_follow_the_same_rule(self):
        text = (CASE / "packet.txt").read_text()
        page_2 = text[text.index("=== PAGE 2"):]
        page_2 = page_2[:page_2.index("=== PAGE 3")] if "=== PAGE 3" in page_2 else page_2
        packet = read_packet(text + "\n" + page_2.replace("PAGE 2", "PAGE 9"))
        once, = read_packet(text).supplements
        twice, = packet.supplements
        self.assertEqual({k: c.amount for k, c in twice.sourced_income.items()},
                         {k: c.amount for k, c in once.sourced_income.items()})
        self.assertEqual([c.page for c in twice.withholding.cites], [2, 9])

    def test_the_second_reading_still_agrees(self):
        second = copy.deepcopy(SECOND)
        second["pages"].append({"page": 3, "state": "PA", "amounts": [{"amount": 2588, "kind": "tax_paid"}]})
        self.assertEqual(packet_from_extraction(two_pages(withholding=tax(2588)), "t", second).disputes, [])


if __name__ == "__main__":
    unittest.main()
