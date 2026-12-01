"""Offline test for the results export (no model calls)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.results import export_results  # noqa: E402


class ExportResults(unittest.TestCase):
    def test_writes_one_file_per_decision_and_a_summary(self):
        decision = {"claim_id": "CLM-3001", "decision": "approve", "approved_amount_usd": "198.00",
                    "policy_refs": ["EX-201"], "flags": [], "escalate_to": "none",
                    "reply_to_employee": "Hi Daniel,\n\nFinance Operations"}
        runs = [
            {"claim_id": "CLM-3001", "decision": decision, "subtype": "success", "num_turns": 6, "cost_usd": 0.0123},
            {"claim_id": "CLM-3002", "decision": None, "error": "run failed", "cost_usd": 0.0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "results"
            summary = export_results(runs, out)
            saved = json.loads((out / "CLM-3001.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["approved_amount_usd"], "198.00")
            self.assertFalse((out / "CLM-3002.json").exists())
            text = summary.read_text(encoding="utf-8")
            self.assertIn("| CLM-3001 | approve | 198.00 |", text)
            self.assertIn("| CLM-3002 | error |", text)
            self.assertIn("Total model cost for this run: $0.0123", text)


if __name__ == "__main__":
    unittest.main()
