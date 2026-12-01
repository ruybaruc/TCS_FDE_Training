"""Tests for app/store.py: intake validation, unique ids, persistence across restarts."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.store import (  # noqa: E402
    ClaimNotFound, ClaimStore, InvalidClaimId, ValidationError, validate_claim_fields,
)

GOOD = {
    "employee": "Daniel Okafor", "expense_date": "2026-02-26", "category": "meals",
    "vendor": "Bistro 44", "amount": "198.00", "currency": "usd", "receipt": "attached",
    "pre_approval": "", "description": "Lunch with two clients.",
}


class Intake(unittest.TestCase):
    def test_valid_claim_is_normalised(self):
        rec = validate_claim_fields(GOOD)
        self.assertEqual(rec["currency"], "USD")
        self.assertEqual(rec["amount"], "198.00")
        self.assertIsNone(rec["pre_approval"])

    def test_all_problems_reported_together(self):
        with self.assertRaises(ValidationError) as cm:
            validate_claim_fields({"employee": "", "expense_date": "26/02/2026", "category": "snacks",
                                   "vendor": "X", "amount": "-5", "currency": "DOLLARS",
                                   "receipt": "maybe"})
        problems = " | ".join(cm.exception.problems)
        for expected in ("employee is required", "expense_date must be", "category must be",
                         "amount must be greater than zero", "currency must be", "receipt must be"):
            self.assertIn(expected, problems)

    def test_empty_claim_is_refused_with_help(self):
        with self.assertRaises(ValidationError) as cm:
            validate_claim_fields({"employee": "", "amount": None})
        self.assertIn("claim is empty", cm.exception.problems[0])

    def test_amount_with_three_decimals_is_refused(self):
        with self.assertRaises(ValidationError):
            validate_claim_fields(dict(GOOD, amount="10.005"))

    def test_non_numeric_amount_is_refused(self):
        with self.assertRaises(ValidationError):
            validate_claim_fields(dict(GOOD, amount="a lot"))

    def test_description_length_limit(self):
        with self.assertRaises(ValidationError):
            validate_claim_fields(dict(GOOD, description="x" * 2001))


class Persistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_submitted_claim_is_one_file_and_survives_restart(self):
        rec = ClaimStore(self.root).submit(GOOD)
        self.assertTrue(rec["id"].startswith("CLM-"))
        self.assertEqual(list((self.root / "inbox").glob("*.json")), [self.root / "inbox" / f"{rec['id']}.json"])
        # a brand new store object, as after restarting the application
        again = ClaimStore(self.root).get_claim(rec["id"])
        self.assertEqual(again["vendor"], "Bistro 44")
        self.assertIn("submitted_at", again)

    def test_ids_are_unique(self):
        store = ClaimStore(self.root)
        ids = {store.submit(GOOD)["id"] for _ in range(25)}
        self.assertEqual(len(ids), 25)

    def test_duplicate_explicit_id_is_refused(self):
        store = ClaimStore(self.root)
        store.submit(GOOD, claim_id="CLM-3001")
        with self.assertRaises(Exception) as cm:
            store.submit(GOOD, claim_id="CLM-3001")
        self.assertIn("already exists", str(cm.exception))

    def test_path_like_ids_are_refused(self):
        store = ClaimStore(self.root)
        for bad in ("../secrets", "CLM-../../x", "clm-1", "", None, "CLM-"):
            with self.assertRaises(InvalidClaimId, msg=repr(bad)):
                store.get_claim(bad)

    def test_unknown_claim_is_not_found(self):
        with self.assertRaises(ClaimNotFound):
            ClaimStore(self.root).get_claim("CLM-9999")

    def test_decision_and_session_round_trip(self):
        store = ClaimStore(self.root)
        store.submit(GOOD, claim_id="CLM-3001")
        self.assertIsNone(store.get_decision("CLM-3001"))
        store.save_decision("CLM-3001", {"decision": "approve"})
        store.save_session("CLM-3001", {"session_id": "abc"})
        # survives a restart
        fresh = ClaimStore(self.root)
        self.assertEqual(fresh.get_decision("CLM-3001"), {"decision": "approve"})
        self.assertEqual(fresh.get_session("CLM-3001"), {"session_id": "abc"})
        self.assertTrue(fresh.list_claims()[0].has_decision)

    def test_cannot_save_decision_for_missing_claim(self):
        with self.assertRaises(ClaimNotFound):
            ClaimStore(self.root).save_decision("CLM-4444", {"decision": "approve"})

    def test_no_temp_files_left_behind(self):
        ClaimStore(self.root).submit(GOOD, claim_id="CLM-3001")
        leftovers = list((self.root / "inbox").glob("*.tmp"))
        self.assertEqual(leftovers, [])
        json.loads((self.root / "inbox" / "CLM-3001.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
