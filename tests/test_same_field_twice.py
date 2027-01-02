"""Two lines on one page that fill the same worksheet field."""
import copy
import unittest

from k1trace.packet import read_packet

from tests.test_reader_ai import GOOD
from tests.test_state_pages import INCOME, WITHHELD, draft_of, errors, income, tax, two_pages
from k1trace.model import ClientContext
from k1trace.populate import populate

GAIN = "STATE_AMOUNTS|PA|state_use_amount:net gain on property"


def with_income(*lines):
    data = copy.deepcopy(GOOD)
    data["state_pages"][0]["income"] = [x for line in lines for x in income(*line)]
    return data


class TwoLinesOnePage(unittest.TestCase):
    def test_short_and_long_term_gains_do_not_lose_one_of_them(self):
        draft = draft_of(with_income((84310,), (12000, "net gain on property"), (30000, "net gain on property")))
        self.assertNotIn(GAIN, draft.as_map())
        self.assertEqual(draft.as_map()[INCOME], 84310)
        flag = next(f for f in draft.flags if f.code == "SAME_FIELD_TWICE")
        self.assertIn("PA schedule has more than one line for net gain on property income on page 2: "
                      "12,000 and 30,000.", flag.message)
        self.assertEqual(errors(draft), ["SAME_FIELD_TWICE"])

    def test_every_further_line_is_listed(self):
        draft = draft_of(with_income((1, "other"), (2, "other"), (1, "other")))
        flag = next(f for f in draft.flags if f.code == "SAME_FIELD_TWICE")
        self.assertEqual(len(flag.cites), 3)
        # The withholding is there; its income is only waiting for a person.
        self.assertEqual(errors(draft), ["SAME_FIELD_TWICE"])

    def test_a_resident_is_not_stopped_by_income_that_is_not_entered(self):
        self.assertEqual(errors(draft_of(with_income((1, "other"), (2, "other")), home="PA")), [])

    def test_a_federal_box_with_two_codes(self):
        data = copy.deepcopy(GOOD)
        data["federal_boxes"] += [
            {"box": "11", "label": f"Other income, code {c}", "amount": n, "quote": f"11 {c} {n}"}
            for c, n in (("A", 700), ("I", 900))]
        draft = draft_of(data)
        self.assertNotIn("FED_K1_1065|US|other_income", draft.as_map())
        self.assertEqual(errors(draft), ["SAME_FIELD_TWICE"])
        self.assertIn("federal form has more than one line for box 11 on page 1: 700 and 900",
                      next(f for f in draft.flags if f.code == "SAME_FIELD_TWICE").message)

    def test_another_page_cannot_hide_it(self):
        data = two_pages(income=income(12000))
        data["state_pages"][0]["income"] += income(9000)
        draft = draft_of(data)
        self.assertNotIn(INCOME, draft.as_map())
        self.assertEqual(errors(draft), ["STATE_PAGES_CONFLICT"])
        flag = next(f for f in draft.flags if f.code == "STATE_PAGES_CONFLICT")
        self.assertEqual(len(flag.cites), 3)
        self.assertEqual(draft.as_map()[WITHHELD], 2588)


class TextPackets(unittest.TestCase):
    def draft(self, federal="", state=""):
        text = ("=== PAGE 1 | Schedule K-1 (Form 1065) | 2025 ===\nEntity: Test LP\nEIN: 00-0000001\n"
                f"Box 1 | Ordinary business income (loss) | 10,000\n{federal}"
                f"=== PAGE 2 | PA Schedule NRK-1 | 2025 ===\nBasis: nonresident\nIncome | business | 10,000\n{state}")
        return populate(read_packet(text), ClientContext("MI"))

    def test_the_last_line_no_longer_wins_in_silence(self):
        for state in ("Withholding | 200\nWithholding | 107\n", "Composite tax | 200\nComposite tax | 107\n",
                      "PTET credit | 200\nPTET credit | 107\n", "Income | interest | 200\nIncome | interest | 107\n",
                      "Addition | taxes | 200\nAddition | taxes | 107\n",
                      "Subtraction | bonds | 200\nSubtraction | bonds | 107\n"):
            draft = self.draft(state=state)
            self.assertEqual(errors(draft), ["SAME_FIELD_TWICE"], state)
            self.assertFalse({200, 107} & set(draft.as_map().values()), state)
        self.assertEqual(errors(self.draft(federal="Box 5 | Interest | 200\nBox 5 | Interest | 107\n")),
                         ["SAME_FIELD_TWICE"])

    def test_a_repeated_amount_is_pointed_out(self):
        draft = self.draft(state="Withholding | 307\nWithholding | 307\n")
        self.assertEqual(draft.as_map()[WITHHELD], 307)
        self.assertEqual(errors(draft), [])
        self.assertIn("LINE_NOT_UNDERSTOOD", [f.code for f in draft.flags])


if __name__ == "__main__":
    unittest.main()
