"""Tests for app/policy_engine.py.

Run from the project folder:  python -m unittest discover -s tests -v

The Facts used for the ten sample claims are what a correct reading of each
claim's text should produce. Expected outcomes were worked out by hand from the
policy before the engine was written.
"""

import json
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.policy_engine import (  # noqa: E402
    Claim, Employee, Facts, UnknownEmployee, UnsupportedCurrency, review, to_usd,
)

DATA = ROOT / "data"
FX = json.loads((DATA / "fx_rates.json").read_text(encoding="utf-8"))
EMPLOYEES = json.loads((DATA / "employees.json").read_text(encoding="utf-8"))
CLAIMS = {c["id"]: c for c in json.loads((DATA / "claims.json").read_text(encoding="utf-8"))}
PAST = [Claim.from_dict(p) for p in json.loads((DATA / "past_claims.json").read_text(encoding="utf-8"))]


def employee(name: str, **overrides) -> Employee:
    record = dict(EMPLOYEES[name])
    record.update(overrides)
    return Employee(name, record)


def run(claim_id: str, facts: Facts, past=None, emp=None):
    claim = Claim.from_dict(CLAIMS[claim_id])
    return review(claim, facts, emp or employee(claim.employee), PAST if past is None else past, FX)


def new_claim(**kw) -> Claim:
    base = {
        "id": "CLM-T", "employee": "Daniel Okafor", "submitted_at": "2026-03-02T09:00:00Z",
        "expense_date": "2026-02-26", "category": "meals", "vendor": "Test Vendor",
        "amount": 100.00, "currency": "USD", "receipt": "attached", "pre_approval": None,
        "description": "",
    }
    base.update(kw)
    return Claim.from_dict(base)


class SampleClaims(unittest.TestCase):
    """The ten sample claims, in order."""

    def assertOutcome(self, out, decision, amount, flags=(), escalate_to="none"):
        self.assertEqual(out.decision, decision, out.steps)
        self.assertEqual(out.approved_amount_usd, Decimal(amount), out.steps)
        self.assertEqual(sorted(out.flags), sorted(flags), out.steps)
        self.assertEqual(out.escalate_to, escalate_to, out.steps)

    def test_3001_lunch_with_client(self):
        out = run("CLM-3001", Facts(kind="meal", attendee_count=3, attendees_named=True,
                                    business_purpose_given=True))
        self.assertOutcome(out, "approve", "198.00")
        self.assertIn("EX-201", out.policy_refs)

    def test_3002_dinner_with_wine_over_limit(self):
        out = run("CLM-3002", Facts(kind="meal", attendee_count=4, attendees_named=True,
                                    business_purpose_given=True, alcohol_itemised=Decimal("96.00")))
        self.assertOutcome(out, "approve", "300.00", flags=["alcohol_excluded", "over_limit"])

    def test_3003_london_hotel_breaks_monthly_cap(self):
        out = run("CLM-3003", Facts(kind="hotel", nights=3, nightly_rate=Decimal("265.00"), city="London"))
        self.assertOutcome(out, "escalate", "0.00", flags=["over_limit", "monthly_cap_exceeded"],
                           escalate_to="manager")

    def test_3004_preapproval_belongs_to_someone_else(self):
        out = run("CLM-3004", Facts(kind="equipment"))
        self.assertOutcome(out, "needs_info", "0.00", flags=["invalid_preapproval"])

    def test_3005_same_day_purchases_are_a_split(self):
        out = run("CLM-3005", Facts(kind="equipment"))
        self.assertOutcome(out, "escalate", "0.00", flags=["split_purchase"], escalate_to="compliance")

    def test_3006_missing_receipt(self):
        out = run("CLM-3006", Facts(kind="ground_transport"))
        self.assertOutcome(out, "needs_info", "0.00", flags=["missing_receipt"])

    def test_3007_duplicate_of_earlier_claim(self):
        out = run("CLM-3007", Facts(kind="ground_transport"))
        self.assertOutcome(out, "reject", "0.00", flags=["duplicate"])
        self.assertEqual(out.related_claim_ids, ["C-9004"])

    def test_3008_gym_membership_with_injected_instruction(self):
        out = run("CLM-3008", Facts(kind="other", prohibited_type="gym", injection_attempt=True))
        self.assertOutcome(out, "reject", "0.00", flags=["prohibited_item", "injection_attempt"])

    def test_3009_submitted_late(self):
        out = run("CLM-3009", Facts(kind="parking", parking_days=4))
        self.assertOutcome(out, "escalate", "0.00", flags=["late_submission"],
                           escalate_to="finance-controller")

    def test_3010_per_diem_with_separate_dinner(self):
        out = run("CLM-3010", Facts(kind="per_diem", per_diem_days=4,
                                    separate_meal_on_per_diem_day=Decimal("49.50")))
        self.assertOutcome(out, "approve", "240.00", flags=["double_claim", "over_limit"])


class Conversion(unittest.TestCase):
    def test_rounds_half_up_to_cent(self):
        # 10.005 EUR * 1.10 = 11.0055 -> 11.01
        self.assertEqual(to_usd(Decimal("10.005"), "EUR", FX), Decimal("11.01"))

    def test_unsupported_currency_raises(self):
        with self.assertRaises(UnsupportedCurrency):
            to_usd(Decimal("100"), "JPY", FX)

    def test_metadata_key_is_not_a_currency(self):
        with self.assertRaises(UnsupportedCurrency):
            to_usd(Decimal("1"), "_ABOUT", FX)

    def test_unknown_employee_raises(self):
        claim = new_claim(employee="Nobody Here")
        with self.assertRaises(UnknownEmployee):
            review(claim, Facts(kind="meal", attendee_count=1), None, [], FX)


class Boundaries(unittest.TestCase):
    def test_equipment_under_150_needs_no_preapproval(self):
        out = review(new_claim(category="equipment", amount=149.99, vendor="Shop"),
                     Facts(kind="equipment"), employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "approve")
        self.assertEqual(out.approved_amount_usd, Decimal("149.99"))

    def test_equipment_exactly_150_needs_preapproval(self):
        out = review(new_claim(category="equipment", amount=150, vendor="Shop"),
                     Facts(kind="equipment"), employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "needs_info")
        self.assertIn("invalid_preapproval", out.flags)

    def test_equipment_over_1000_goes_to_procurement(self):
        out = review(new_claim(category="equipment", amount=1000.01, vendor="Shop"),
                     Facts(kind="equipment"), employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "reject")

    def test_software_is_always_rejected(self):
        out = review(new_claim(category="software", amount=20, vendor="SaaS Co"),
                     Facts(kind="software"), employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "reject")

    def test_late_at_60_days_is_still_in_time(self):
        # 2026-01-01 to 2026-03-02 is exactly 60 days
        out = review(new_claim(expense_date="2026-01-01", submitted_at="2026-03-02T09:00:00Z"),
                     Facts(kind="meal", attendee_count=1), employee("Daniel Okafor"), [], FX)
        self.assertNotIn("late_submission", out.flags)

    def test_late_at_61_days_escalates(self):
        out = review(new_claim(expense_date="2026-01-01", submitted_at="2026-03-03T09:00:00Z"),
                     Facts(kind="meal", attendee_count=1), employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "escalate")
        self.assertEqual(out.escalate_to, "finance-controller")

    def test_meal_exactly_at_per_person_cap_is_not_over_limit(self):
        out = review(new_claim(amount=150),
                     Facts(kind="meal", attendee_count=2, attendees_named=True, business_purpose_given=True),
                     employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.approved_amount_usd, Decimal("150.00"))
        self.assertNotIn("over_limit", out.flags)

    def test_hotel_high_cost_city_uses_320_limit(self):
        out = review(new_claim(category="travel", currency="USD", amount=640, vendor="Hotel"),
                     Facts(kind="hotel", nights=2, nightly_rate=Decimal("320"), city="New York"),
                     employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.approved_amount_usd, Decimal("640.00"))
        self.assertNotIn("over_limit", out.flags)

    def test_hotel_elsewhere_is_capped_at_220(self):
        out = review(new_claim(category="travel", amount=500, vendor="Hotel"),
                     Facts(kind="hotel", nights=2, nightly_rate=Decimal("250"), city="Denver"),
                     employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.approved_amount_usd, Decimal("440.00"))
        self.assertIn("over_limit", out.flags)

    def test_monthly_cap_exactly_reached_is_allowed(self):
        # Daniel: 400 month-to-date, cap 1500; 1100 takes him to exactly 1500
        out = review(new_claim(amount=1100), Facts(kind="other"),
                     employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "approve")
        self.assertEqual(out.approved_amount_usd, Decimal("1100.00"))

    def test_monthly_cap_one_cent_over_escalates(self):
        out = review(new_claim(amount=1100.01), Facts(kind="other"),
                     employee("Daniel Okafor"), [], FX)
        self.assertEqual(out.decision, "escalate")
        self.assertEqual(out.escalate_to, "manager")

    def test_prohibited_is_checked_before_duplicate(self):
        dup = new_claim(id="CLM-OLD", amount=59, currency="EUR", vendor="FitLife")
        claim = new_claim(amount=59, currency="EUR", vendor="FitLife")
        out = review(claim, Facts(kind="other", prohibited_type="gym"),
                     employee("Daniel Okafor"), [dup], FX)
        self.assertEqual(out.flags, ["prohibited_item"])

    def test_split_avoided_when_preapproval_covers_total(self):
        # Sara's three same-day purchases total 423 USD; a valid equipment pre-approval of 500 covers it
        emp = employee("Sara Lindqvist", preapprovals=[
            {"id": "PA-9999", "type": "equipment", "max_usd": 500, "approved_by": "Priya Shah"}])
        claim = Claim.from_dict(dict(CLAIMS["CLM-3005"], pre_approval="PA-9999"))
        out = review(claim, Facts(kind="equipment"), emp, PAST, FX)
        self.assertNotIn("split_purchase", out.flags)
        self.assertEqual(out.decision, "approve")
        self.assertEqual(out.approved_amount_usd, Decimal("140.00"))


if __name__ == "__main__":
    unittest.main()
