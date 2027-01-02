"""The AI reader's conversion and the upload flow, tested without calling the API."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k1trace import server
from k1trace.checks import blocking
from k1trace.model import ClientContext
from k1trace.plan import load_rules
from k1trace.populate import populate
from k1trace.reader_ai import SCHEMA, packet_from_extraction

GOOD = {
    "entity_name": "Keystone Freight Partners LP", "ein": "23-4567890", "form_type": "1065",
    "tax_year": 2025, "owner_name": "Jordan Avery", "owner_state": "MI", "final_k1": False,
    "federal_page": 1,
    "federal_boxes": [
        {"box": "1", "label": "Ordinary business income (loss)", "amount": 84310, "quote": "1 Ordinary business income (loss) 84,310"},
        {"box": "5", "label": "Interest income", "amount": 1150, "quote": "5 Interest income 1,150"},
    ],
    "state_pages": [{
        "state": "PA", "form_name": "Schedule NRK-1", "page": 2, "basis": "nonresident",
        "income": [{"income_class": "business", "amount": 84310, "quote": "1 Pennsylvania-source business income 84,310"}],
        "withholding": {"amount": 2588, "quote": "2 Pennsylvania income tax withheld 2,588"},
        "composite_tax": None, "ptet_credit": None, "additions": [], "subtractions": [],
    }],
    "ptet_statements": [], "other_notes": [], "unreadable": [],
}


SECOND = {"pages": [
    {"page": 1, "state": None, "amounts": [{"amount": 84310, "kind": "federal_box"}, {"amount": 1150, "kind": "federal_box"}]},
    {"page": 2, "state": "PA", "amounts": [{"amount": 84310, "kind": "income"}, {"amount": 2588, "kind": "tax_paid"}]},
]}


class SecondReading(unittest.TestCase):
    def disputes(self, data, second=SECOND):
        return [d.text for d in packet_from_extraction(data, "t", second).disputes]

    def test_two_readings_that_agree_raise_nothing(self):
        self.assertEqual(self.disputes(GOOD), [])

    def test_misread_amount_is_caught(self):
        bad = json.loads(json.dumps(GOOD)); bad["federal_boxes"][0]["amount"] = 84810
        found = self.disputes(bad)
        self.assertTrue(any("84,310" in d for d in found) and any("84,810" in d for d in found))

    def test_swapped_income_and_tax_is_caught(self):
        bad = json.loads(json.dumps(GOOD)); page = bad["state_pages"][0]
        page["income"][0]["amount"], page["withholding"]["amount"] = 2588, 84310
        self.assertTrue(any("disagree" in d for d in self.disputes(bad)))

    def test_dropped_page_and_wrong_state_are_caught(self):
        dropped = json.loads(json.dumps(GOOD)); dropped["state_pages"] = []
        self.assertTrue(self.disputes(dropped))
        wrong = json.loads(json.dumps(GOOD)); wrong["state_pages"][0]["state"] = "NJ"
        self.assertTrue(any("NJ" in d and "PA" in d for d in self.disputes(wrong)))

    def test_a_dispute_blocks_the_draft(self):
        bad = json.loads(json.dumps(GOOD)); bad["federal_boxes"][0]["amount"] = 84810
        draft = populate(packet_from_extraction(bad, "t", SECOND), ClientContext("MI"), rules=load_rules())
        self.assertIn("READERS_DISAGREE", {f.code for f in blocking(draft.flags)})


class Conversion(unittest.TestCase):
    def test_extraction_becomes_a_planned_worksheet(self):
        packet = packet_from_extraction(GOOD, "t")
        got = populate(packet, ClientContext("MI"), rules=load_rules()).as_map()
        self.assertEqual(got, {
            "FED_K1_1065|US|ordinary_business_income": 84310, "FED_K1_1065|US|interest_income": 1150,
            "STATE_AMOUNTS|PA|state_use_amount:business": 84310, "STATE_AMOUNTS|PA|state_tax_withheld": 2588})

    def test_every_amount_keeps_page_and_quote(self):
        packet = packet_from_extraction(GOOD, "t")
        cite = packet.supplements[0].withholding.cite
        self.assertEqual(cite.page, 2)
        self.assertIn("2,588", cite.text)
        self.assertEqual(packet.pages[1]["lines"][cite.line - 1], "Withholding | 2,588")

    def test_a_box_reported_twice_goes_to_a_person(self):
        bad = json.loads(json.dumps(GOOD))
        bad["federal_boxes"].append({"box": "1", "label": "dup", "amount": 5, "quote": "1 ... 5"})
        packet = packet_from_extraction(bad, "t")
        draft = populate(packet, ClientContext("MI"), rules=load_rules())
        self.assertIn("SAME_FIELD_TWICE", {f.code for f in blocking(draft.flags)})
        self.assertNotIn("FED_K1_1065|US|ordinary_business_income", draft.as_map())

    def test_unreadable_text_becomes_a_flag_not_a_number(self):
        bad = json.loads(json.dumps(GOOD))
        bad["unreadable"].append({"page": 2, "quote": "smudged amount near line 3"})
        draft = populate(packet_from_extraction(bad, "t"), ClientContext("MI"), rules=load_rules())
        self.assertIn("LINE_NOT_UNDERSTOOD", {f.code for f in draft.flags})

    def test_checks_catch_a_misread_amount_only_when_it_breaks_the_form(self):
        # The model swaps income and withholding on the state page. Nothing on
        # the page contradicts it, so the checks stay quiet: this is a limit.
        swapped = json.loads(json.dumps(GOOD))
        page = swapped["state_pages"][0]
        page["income"][0]["amount"], page["withholding"]["amount"] = 2588, 84310
        draft = populate(packet_from_extraction(swapped, "t"), ClientContext("MI"), rules=load_rules())
        self.assertEqual(blocking(draft.flags), [])

    def test_ptet_statement_from_the_model(self):
        data = json.loads(json.dumps(GOOD))
        data["state_pages"] = []
        data["ptet_statements"] = [{"state": "MI", "page": 2, "quote": "elected MI FTE tax; share 3,570",
                                    "share_paid": 3570, "election_date": "2026-09-10", "paid_timely": None}]
        draft = populate(packet_from_extraction(data, "t"), ClientContext("MI"), rules=load_rules())
        self.assertEqual(draft.as_map()["RESIDENT_STATE|MI|ptet_paid_pending_confirmation"], 3570)

    def test_schema_is_closed(self):
        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(SCHEMA)


class UploadFlow(unittest.TestCase):
    def test_upload_reads_once_then_replans_for_free(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "UPLOADS", Path(tmp)), \
                mock.patch("k1trace.reader_ai.read_twice",
                           return_value=(GOOD, SECOND, {"model": "m", "seconds": 1.0, "input_tokens": 1, "output_tokens": 1})) as call:
            uid = server.read_upload(b"%PDF-1.4 fake", "k1.pdf")
            self.assertEqual(server.read_upload(b"%PDF-1.4 fake", "k1.pdf"), uid)
            self.assertEqual(call.call_count, 1)
            mi = server.upload_payload(uid)
            pa = server.upload_payload(uid, "PA")
            self.assertEqual(mi["context"]["resident_state"], "MI")
            self.assertTrue(any(e["worksheet"] == "STATE_AMOUNTS" for e in mi["planned"]["entries"]))
            self.assertFalse(any(e["worksheet"] == "STATE_AMOUNTS" for e in pa["planned"]["entries"]))
            self.assertEqual(call.call_count, 1)

    def test_non_pdf_is_refused(self):
        with self.assertRaises(ValueError):
            server.read_upload(b"hello", "x.txt")


if __name__ == "__main__":
    unittest.main()
