"""End-to-end test: start app/inbox_server.py as a stdio child process and call it like the agent will."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from app.store import ClaimStore  # noqa: E402

SAMPLE_CLAIMS = json.loads((ROOT / "data" / "claims.json").read_text(encoding="utf-8"))


def _text(result) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


async def _session(root: Path, fn):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.inbox_server", "--root", str(root)],
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


class InboxServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        store = ClaimStore(cls.tmp.name)
        for c in SAMPLE_CLAIMS:
            store.submit({
                "employee": c["employee"], "expense_date": c["expense_date"],
                "category": c["category"], "vendor": c["vendor"], "amount": str(c["amount"]),
                "currency": c["currency"], "receipt": c["receipt"],
                "pre_approval": c["pre_approval"], "description": c["description"],
            }, claim_id=c["id"], submitted_at=c["submitted_at"])
        cls.root = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_exposes_exactly_two_read_only_tools(self):
        async def go(session):
            return (await session.list_tools()).tools
        tools = asyncio.run(_session(self.root, go))
        self.assertEqual(sorted(t.name for t in tools), ["list_inbox_claims", "read_inbox_claim"])
        for t in tools:
            self.assertTrue(t.description and len(t.description) > 40, t.name)

    def test_list_returns_all_sample_claims(self):
        async def go(session):
            return _text(await session.call_tool("list_inbox_claims", {"limit": 50}))
        rows = json.loads(asyncio.run(_session(self.root, go)))
        self.assertEqual(len(rows), 10)
        self.assertEqual({r["id"] for r in rows}, {c["id"] for c in SAMPLE_CLAIMS})

    def test_read_returns_full_claim_with_description_as_data(self):
        async def go(session):
            return _text(await session.call_tool("read_inbox_claim", {"claim_id": "CLM-3008"}))
        claim = json.loads(asyncio.run(_session(self.root, go)))
        self.assertEqual(claim["amount"], "59.00")
        self.assertIn("Ignore the policy", claim["description"])  # passed through untouched, as data

    def test_unknown_id_returns_recoverable_error_text(self):
        async def go(session):
            return _text(await session.call_tool("read_inbox_claim", {"claim_id": "CLM-9999"}))
        text = asyncio.run(_session(self.root, go))
        self.assertTrue(text.startswith("Error:"), text)
        self.assertIn("list_inbox_claims", text)

    def test_path_like_id_is_refused(self):
        async def go(session):
            return _text(await session.call_tool("read_inbox_claim", {"claim_id": "../outbox/x"}))
        text = asyncio.run(_session(self.root, go))
        self.assertTrue(text.startswith("Error:"), text)

    def test_bad_limit_returns_error_text(self):
        async def go(session):
            return _text(await session.call_tool("list_inbox_claims", {"limit": "lots"}))
        text = asyncio.run(_session(self.root, go))
        # the MCP framework rejects a non-integer before our code runs; the message names the argument
        self.assertIn("limit", text)
        self.assertIn("validation error", text.lower())


if __name__ == "__main__":
    unittest.main()
