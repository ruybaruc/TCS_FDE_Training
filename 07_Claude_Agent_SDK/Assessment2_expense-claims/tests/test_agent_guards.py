"""Offline tests for the agent's guardrails and configuration. No model calls are made here."""

import json
import os
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent import BLOCKED_BUILTINS, EXPECTED_TOOL_IDS, ReviewAgent  # noqa: E402
from app.cli import cmd_seed  # noqa: E402
from app.config import ConfigError, Settings  # noqa: E402
from app.policy_engine import Claim, Employee, Facts, review  # noqa: E402
from app.store import ClaimStore  # noqa: E402
from app.tools import ReviewData, outcome_to_dict  # noqa: E402

DATA = ROOT / "data"
SAMPLES = {c["id"]: c for c in json.loads((DATA / "claims.json").read_text(encoding="utf-8"))}
GOOD_REPLY = ("Hi Daniel,\n\nThank you for your lunch claim. It is recommended for approval, and a "
              "finance reviewer will make the final decision.\n\nFinance Operations")


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClaimStore(self.tmp.name)
        for cid in ("CLM-3001", "CLM-3008"):
            c = SAMPLES[cid]
            self.store.submit({k: c[k] for k in ("employee", "expense_date", "category", "vendor", "amount",
                                                 "currency", "receipt", "pre_approval", "description")},
                              claim_id=cid, submitted_at=c["submitted_at"])
        settings = Settings(root=Path(self.tmp.name), data_dir=DATA, model=None, max_turns=20,
                            max_budget_usd=0.5)
        self.agent = ReviewAgent(self.store, settings)

    def tearDown(self):
        self.tmp.cleanup()

    def calculate(self, claim_id, facts):
        """Store the engine result, as the calculate_decision tool does."""
        data = self.agent.data
        claim = Claim.from_dict(self.store.get_claim(claim_id))
        out = review(claim, Facts.from_dict(facts), data.employee_for(claim), data.past, data.fx)
        self.store.save_calculation(claim_id, outcome_to_dict(out))

    def test_builtin_tools_are_not_allowed(self):
        reason = self.agent._check_call("CLM-3001", "Bash", {"command": "rm -rf /"})
        self.assertIn("not an allowed tool", reason)

    def test_unknown_mcp_tool_is_denied(self):
        self.assertIsNotNone(self.agent._check_call("CLM-3001", "mcp__evil__run", {}))

    def test_allowed_tool_passes(self):
        self.assertIsNone(self.agent._check_call("CLM-3001", "mcp__claims_inbox__read_inbox_claim",
                                                 {"claim_id": "CLM-3001"}))

    def test_other_claim_id_is_denied(self):
        reason = self.agent._check_call("CLM-3001", "mcp__claims_inbox__read_inbox_claim",
                                        {"claim_id": "CLM-3008"})
        self.assertIn("only for CLM-3001", reason)

    def test_save_before_calculate_is_denied(self):
        reason = self.agent._check_call("CLM-3001", "mcp__expense_tools__save_decision",
                                        {"claim_id": "CLM-3001", "reply_to_employee": GOOD_REPLY})
        self.assertIn("call calculate_decision first", reason)

    def test_bad_reply_is_denied_by_the_hook_guard(self):
        self.calculate("CLM-3001", {"kind": "meal", "attendee_count": 3, "attendees_named": True,
                                    "business_purpose_given": True})
        reason = self.agent._check_call("CLM-3001", "mcp__expense_tools__save_decision", {
            "claim_id": "CLM-3001",
            "reply_to_employee": "Hi Daniel,\n\nThis will be reimbursed.\n\nFinance Operations"})
        self.assertIn("reply rejected by the guard", reason)
        self.assertIn("payment", reason)

    def test_good_reply_passes_the_hook_guard(self):
        self.calculate("CLM-3001", {"kind": "meal", "attendee_count": 3, "attendees_named": True,
                                    "business_purpose_given": True})
        self.assertIsNone(self.agent._check_call("CLM-3001", "mcp__expense_tools__save_decision",
                                                 {"claim_id": "CLM-3001", "reply_to_employee": GOOD_REPLY}))

    def test_options_lock_the_agent_down(self):
        opts = self.agent._options("CLM-3001", resume=None)
        self.assertEqual(opts.tools, [])                     # no built-in tools at all
        self.assertEqual(set(opts.allowed_tools), EXPECTED_TOOL_IDS)
        self.assertEqual(len(opts.allowed_tools), 6)
        for name in ("Bash", "Read", "Write", "Edit"):
            self.assertIn(name, opts.disallowed_tools)
        self.assertEqual(opts.max_turns, 20)
        self.assertEqual(opts.max_budget_usd, 0.5)
        self.assertEqual(set(opts.mcp_servers), {"expense_tools", "claims_inbox"})
        self.assertEqual(opts.mcp_servers["claims_inbox"]["type"], "stdio")
        self.assertIn("PreToolUse", opts.hooks)

    def test_options_resume_a_saved_session(self):
        self.assertEqual(self.agent._options("CLM-3001", resume="abc-123").resume, "abc-123")

    def test_follow_up_refused_before_review(self):
        import asyncio
        from app.store import StoreError
        with self.assertRaises(StoreError) as cm:
            asyncio.run(self.agent.follow_up("CLM-3001", "why?"))
        self.assertIn("has not been reviewed", str(cm.exception))

    def test_hook_denies_and_audits(self):
        import asyncio
        hook = self.agent._guard_hook("CLM-3001")
        out = asyncio.run(hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}, None, None))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        out = asyncio.run(hook({"tool_name": "mcp__claims_inbox__read_inbox_claim",
                                "tool_input": {"claim_id": "CLM-3001"}}, None, None))
        self.assertEqual(out, {})
        trace = (self.store.logs / "trace-CLM-3001.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(trace), 2)
        self.assertFalse(json.loads(trace[0])["allowed"])
        self.assertTrue(json.loads(trace[1])["allowed"])


class PromptGuidance(unittest.TestCase):
    def test_per_diem_days_rule_is_in_the_prompt(self):
        from app.agent import SYSTEM_PROMPT
        self.assertIn("per_diem_days counts only full days away overnight", SYSTEM_PROMPT)
        self.assertIn("is 4 per-diem days, not 5", SYSTEM_PROMPT)


class ConfigTests(unittest.TestCase):
    def test_missing_api_key_gives_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as cm:
                Settings.from_env(Path(tmp))
            self.assertIn("ANTHROPIC_API_KEY", str(cm.exception))

    def test_dotenv_is_read_and_env_wins(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            (Path(tmp) / ".env").write_text('ANTHROPIC_API_KEY="from-file"\nEXPENSE_MAX_TURNS=7\n',
                                            encoding="utf-8")
            s = Settings.from_env(Path(tmp))
            self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "from-file")
            self.assertEqual(s.max_turns, 7)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"ANTHROPIC_API_KEY": "from-env"}, clear=True):
            (Path(tmp) / ".env").write_text("ANTHROPIC_API_KEY=from-file\n", encoding="utf-8")
            Settings.from_env(Path(tmp))
            self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "from-env")

    def test_bad_limits_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"ANTHROPIC_API_KEY": "k", "EXPENSE_MAX_BUDGET_USD": "0"}, clear=True):
            with self.assertRaises(ConfigError):
                Settings.from_env(Path(tmp))


class SeedCommand(unittest.TestCase):
    def test_seed_loads_all_ten_once(self):
        import argparse
        with tempfile.TemporaryDirectory() as tmp:
            store = ClaimStore(tmp)
            self.assertEqual(cmd_seed(store, argparse.Namespace()), 0)
            self.assertEqual(len(store.list_claims(limit=50)), 10)
            self.assertEqual(store.get_claim("CLM-3001")["submitted_at"], "2026-03-02T09:10:00Z")
            cmd_seed(store, argparse.Namespace())  # second run adds nothing
            self.assertEqual(len(store.list_claims(limit=50)), 10)


if __name__ == "__main__":
    unittest.main()
