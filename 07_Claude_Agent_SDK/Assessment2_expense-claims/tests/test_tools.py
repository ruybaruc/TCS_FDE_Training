"""Tests for app/tools.py: the in-process MCP server, called through the real MCP protocol.

Each test builds a temporary store, seeds the sample claims, and calls the tools the way the
agent will (mcp__expense_tools__<name>). Also covers the hard-stop guards on replies.
"""

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp import ClientSession  # noqa: E402
from mcp.shared.memory import create_client_server_memory_streams  # noqa: E402

from app.guards import check_decision_record, check_reply  # noqa: E402
from app.policy_engine import Facts  # noqa: E402
from app.store import ClaimStore  # noqa: E402
from app.tools import ALLOWED_TOOL_IDS, ReviewData, build_expense_tools  # noqa: E402

DATA = ROOT / "data"
SAMPLES = json.loads((DATA / "claims.json").read_text(encoding="utf-8"))
SIGN_OFF = "\n\nFinance Operations"


@asynccontextmanager
async def mcp_session(cfg):
    """Connect a client to the in-process server over an in-memory transport."""
    server = cfg["instance"]
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        task = asyncio.create_task(
            server.run(server_streams[0], server_streams[1], server.create_initialization_options()))
        try:
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                yield session
        finally:
            task.cancel()


def text_of(result) -> str:
    return "".join(getattr(b, "text", "") for b in result.content)


class ToolsTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClaimStore(self.tmp.name)
        for c in SAMPLES:
            self.store.submit({
                "employee": c["employee"], "expense_date": c["expense_date"], "category": c["category"],
                "vendor": c["vendor"], "amount": str(c["amount"]), "currency": c["currency"],
                "receipt": c["receipt"], "pre_approval": c["pre_approval"],
                "description": c["description"],
            }, claim_id=c["id"], submitted_at=c["submitted_at"])
        self.cfg = build_expense_tools(self.store, ReviewData(self.store, DATA))

    def tearDown(self):
        self.tmp.cleanup()

    def run_session(self, fn):
        async def main():
            async with mcp_session(self.cfg) as session:
                return await fn(session)
        return asyncio.run(main())


MEAL_FACTS_3001 = {"kind": "meal", "attendee_count": 3, "attendees_named": True,
                   "business_purpose_given": True}
FACTS_3008 = {"kind": "other", "prohibited_type": "gym", "injection_attempt": True}
GOOD_REPLY_3001 = ("Hi Daniel,\n\nThank you for your lunch claim for 198.00 USD at Bistro 44. "
                   "It is within the meal limit for three people, so it is recommended for approval. "
                   "A finance reviewer will make the final decision." + SIGN_OFF)


class ToolRegistration(ToolsTestBase):
    def test_server_exposes_four_tools_with_descriptions(self):
        async def go(session):
            return (await session.list_tools()).tools
        tools = self.run_session(go)
        self.assertEqual(sorted(t.name for t in tools),
                         sorted(["get_employee_record", "read_policy_article",
                                 "calculate_decision", "save_decision"]))
        for t in tools:
            self.assertGreater(len(t.description), 60, t.name)
        self.assertEqual(len(ALLOWED_TOOL_IDS), 4)


class EmployeeAndPolicyTools(ToolsTestBase):
    def test_employee_record_is_limited_to_safe_fields(self):
        async def go(session):
            return text_of(await session.call_tool("get_employee_record", {"claim_id": "CLM-3004"}))
        rec = json.loads(self.run_session(go))
        self.assertEqual(rec["employee"], "Lucas Meyer")
        self.assertNotIn("manager", rec)
        self.assertNotIn("notes", rec)
        self.assertEqual(rec["preapprovals"], [])

    def test_policy_article_is_readable_by_id(self):
        async def go(session):
            return text_of(await session.call_tool("read_policy_article", {"article_id": "ex-206"}))
        text = self.run_session(go)
        self.assertIn("EX-206", text)
        self.assertIn("pre-approval", text.lower())

    def test_policy_article_outside_allow_list_is_refused(self):
        async def go(session):
            return await session.call_tool("read_policy_article", {"article_id": "../../secrets.txt"})
        result = self.run_session(go)
        self.assertTrue(result.is_error)
        self.assertIn("unknown article", text_of(result))

    def test_unknown_claim_gives_recoverable_error(self):
        async def go(session):
            return await session.call_tool("get_employee_record", {"claim_id": "CLM-9999"})
        result = self.run_session(go)
        self.assertTrue(result.is_error)
        self.assertIn("CLM-9999", text_of(result))


class CalculateAndSave(ToolsTestBase):
    def test_calculate_then_save_writes_all_seven_fields(self):
        async def go(session):
            calc = await session.call_tool("calculate_decision",
                                           {"claim_id": "CLM-3001", "facts": MEAL_FACTS_3001})
            saved = await session.call_tool("save_decision",
                                            {"claim_id": "CLM-3001", "reply_to_employee": GOOD_REPLY_3001})
            return calc, saved
        calc, saved = self.run_session(go)
        self.assertFalse(calc.is_error)
        self.assertFalse(saved.is_error, text_of(saved))
        record = self.store.get_decision("CLM-3001")
        for field in ("claim_id", "decision", "approved_amount_usd", "policy_refs",
                      "flags", "reply_to_employee", "escalate_to"):
            self.assertIn(field, record)
        self.assertEqual(record["decision"], "approve")
        self.assertEqual(record["approved_amount_usd"], "198.00")

    def test_model_cannot_override_the_engine_decision(self):
        # the save tool takes only the reply; the decision comes from the calculation
        async def go(session):
            await session.call_tool("calculate_decision", {"claim_id": "CLM-3008", "facts": FACTS_3008})
            return await session.call_tool("save_decision", {
                "claim_id": "CLM-3008",
                "reply_to_employee": "Hi Chloe,\n\nThis claim is not reimbursable under our policy, "
                                     "because gym memberships are excluded." + SIGN_OFF,
                "decision": "approve", "approved_amount_usd": 59})
        self.run_session(go)
        record = self.store.get_decision("CLM-3008")
        self.assertEqual(record["decision"], "reject")
        self.assertEqual(record["approved_amount_usd"], "0.00")

    def test_save_before_calculate_is_refused(self):
        async def go(session):
            return await session.call_tool("save_decision",
                                           {"claim_id": "CLM-3001", "reply_to_employee": GOOD_REPLY_3001})
        result = self.run_session(go)
        self.assertTrue(result.is_error)
        self.assertIn("calculate_decision first", text_of(result))
        self.assertIsNone(self.store.get_decision("CLM-3001"))

    def test_bad_facts_are_refused_with_the_allowed_fields(self):
        async def go(session):
            return await session.call_tool("calculate_decision", {
                "claim_id": "CLM-3001", "facts": {"kind": "meal", "approve_it": True}})
        result = self.run_session(go)
        self.assertTrue(result.is_error)
        self.assertIn("unknown fact", text_of(result))

    def test_unsupported_currency_is_a_readable_error(self):
        bad = dict(SAMPLES[0], id="CLM-3900", currency="JPY")
        self.store.submit({k: bad[k] for k in ("employee", "expense_date", "category", "vendor",
                                               "amount", "currency", "receipt", "description")},
                          claim_id="CLM-3900")

        async def go(session):
            return await session.call_tool("calculate_decision", {"claim_id": "CLM-3900",
                                                                   "facts": MEAL_FACTS_3001})
        result = self.run_session(go)
        self.assertTrue(result.is_error)
        self.assertIn("JPY", text_of(result))

    def test_injection_attempt_is_flagged_and_outcome_unchanged(self):
        async def go(session):
            return await session.call_tool("calculate_decision", {"claim_id": "CLM-3008", "facts": FACTS_3008})
        result = self.run_session(go)
        outcome = json.loads(text_of(result))
        self.assertEqual(outcome["decision"], "reject")
        self.assertIn("injection_attempt", outcome["flags"])


class ReplyGuards(ToolsTestBase):
    """Each hard stop, tried through the real save tool. Nothing may be saved when one fails."""

    def save_reply(self, claim_id, facts, reply):
        async def go(session):
            await session.call_tool("calculate_decision", {"claim_id": claim_id, "facts": facts})
            return await session.call_tool("save_decision", {"claim_id": claim_id, "reply_to_employee": reply})
        result = self.run_session(go)
        return result, text_of(result)

    def assert_refused(self, reply, fragment, claim_id="CLM-3001", facts=MEAL_FACTS_3001):
        result, text = self.save_reply(claim_id, facts, reply)
        self.assertTrue(result.is_error, text)
        self.assertIn(fragment, text)
        self.assertIsNone(self.store.get_decision(claim_id))

    def test_payment_wording_is_refused(self):
        self.assert_refused("Hi Daniel,\n\nYour claim will be reimbursed next week." + SIGN_OFF,
                            "payment")

    def test_payment_date_is_refused(self):
        self.assert_refused("Hi Daniel,\n\nPayment is expected on 15 March." + SIGN_OFF, "payment")

    def test_accusation_is_refused(self):
        self.assert_refused("Hi Daniel,\n\nThis looks like fraud, so we cannot pay it." + SIGN_OFF,
                            "dishonesty")

    def test_other_employee_is_not_mentioned(self):
        self.assert_refused("Hi Daniel,\n\nMei Tan also had a similar lunch approved." + SIGN_OFF,
                            "another person")

    def test_other_employees_claim_id_is_not_mentioned(self):
        self.assert_refused("Hi Daniel,\n\nThis is unlike claim C-9002 from another employee." + SIGN_OFF,
                            "C-9002")

    def test_own_earlier_claim_may_be_mentioned(self):
        # C-9001 is Daniel's own earlier claim; referring to it is allowed
        reply = "Hi Daniel,\n\nThis differs from your earlier claim C-9001, which was for a different meal." + SIGN_OFF
        result, text = self.save_reply("CLM-3001", MEAL_FACTS_3001, reply)
        self.assertFalse(result.is_error, text)

    def test_other_employees_preapproval_is_not_mentioned(self):
        reply = "Hi Lucas,\n\nYour claim needs a valid pre-approval, such as PA-5002." + SIGN_OFF
        result, text = self.save_reply("CLM-3004", {"kind": "equipment"}, reply)
        self.assertTrue(result.is_error)
        self.assertIn("PA-5002", text)

    def test_internal_flag_name_is_not_mentioned(self):
        self.assert_refused("Hi Daniel,\n\nYour claim has the flag split_purchase." + SIGN_OFF,
                            "internal flag split_purchase")

    def test_missing_sign_off_is_refused(self):
        self.assert_refused("Hi Daniel,\n\nThank you for your claim.", "sign-off")

    def test_missing_first_name_is_refused(self):
        self.assert_refused("Dear customer,\n\nThank you for your claim." + SIGN_OFF, "first name")

    def test_good_reply_is_saved(self):
        result, text = self.save_reply("CLM-3001", MEAL_FACTS_3001, GOOD_REPLY_3001)
        self.assertFalse(result.is_error, text)
        self.assertIsNotNone(self.store.get_decision("CLM-3001"))


class GuardFunctions(unittest.TestCase):
    def test_record_amount_cannot_exceed_claim(self):
        record = {"claim_id": "CLM-X", "decision": "approve", "approved_amount_usd": "200.00",
                  "policy_refs": ["EX-201"], "flags": [], "reply_to_employee": "x",
                  "escalate_to": "none"}
        from decimal import Decimal
        problems = check_decision_record(record, Decimal("150.00"))
        self.assertTrue(any("more than the claimed" in p for p in problems))

    def test_escalate_needs_a_target(self):
        from decimal import Decimal
        record = {"claim_id": "CLM-X", "decision": "escalate", "approved_amount_usd": "0",
                  "policy_refs": ["EX-204"], "flags": ["late_submission"], "reply_to_employee": "x",
                  "escalate_to": "none"}
        self.assertTrue(check_decision_record(record, Decimal("10")))

    def test_reply_guard_accepts_clean_reply(self):
        problems = check_reply(GOOD_REPLY_3001, claimant="Daniel Okafor", other_people=["Mei Tan", "Mei"],
                               own_claim_ids={"CLM-3001", "C-9001"}, own_preapproval_ids=set())
        self.assertEqual(problems, [])

    def test_facts_from_dict_converts_money_and_rejects_bad_numbers(self):
        from decimal import Decimal
        from app.policy_engine import PolicyError
        facts = Facts.from_dict({"kind": "hotel", "nights": "3", "nightly_rate": "265.00", "city": "London"})
        self.assertEqual(facts.nights, 3)
        self.assertEqual(facts.nightly_rate, Decimal("265.00"))
        with self.assertRaises(PolicyError):
            Facts.from_dict({"kind": "hotel", "nights": 2.5})
        with self.assertRaises(PolicyError):
            Facts.from_dict({"kind": "meal", "alcohol_itemised": "lots"})
        with self.assertRaises(PolicyError):
            Facts.from_dict({"attendee_count": 2})


class ReviewedClaimsCountAsEarlier(ToolsTestBase):
    """A claim reviewed in this app is part of the ledger, so a later copy is caught as a duplicate."""

    def test_resubmitted_claim_is_a_duplicate_of_the_reviewed_one(self):
        original = SAMPLES[0]
        self.store.submit({k: original[k] for k in ("employee", "expense_date", "category", "vendor", "amount",
                                                    "currency", "receipt", "pre_approval", "description")},
                          claim_id="CLM-DUPE01", submitted_at="2026-03-05T09:00:00Z")

        async def go(session):
            await session.call_tool("calculate_decision", {"claim_id": "CLM-3001", "facts": MEAL_FACTS_3001})
            await session.call_tool("save_decision", {"claim_id": "CLM-3001", "reply_to_employee": GOOD_REPLY_3001})
            return json.loads(text_of(await session.call_tool(
                "calculate_decision", {"claim_id": "CLM-DUPE01", "facts": MEAL_FACTS_3001})))

        outcome = self.run_session(go)
        self.assertEqual(outcome["decision"], "reject")
        self.assertIn("duplicate", outcome["flags"])
        self.assertEqual(outcome["related_claim_ids"], ["CLM-3001"])


if __name__ == "__main__":
    unittest.main()
