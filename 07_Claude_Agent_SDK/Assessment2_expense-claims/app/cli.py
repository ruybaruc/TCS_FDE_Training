"""Command-line front end. Run from the project folder:

    python -m app.cli seed                       load data/claims.json into the inbox
    python -m app.cli submit --employee ...      submit a new claim (R1)
    python -m app.cli list                       list claims and whether they have a decision
    python -m app.cli review CLM-3001            run the review agent; shows every tool call (R2)
    python -m app.cli ask CLM-3001 "question"    one follow-up question (R3)
    python -m app.cli chat CLM-3001              follow-up questions until an empty line
    python -m app.cli show CLM-3001              print the saved decision
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Optional

from app.config import ConfigError, ROOT, Settings
from app.store import ClaimStore, StoreError, ValidationError

SAMPLE_FILE = ROOT / "data" / "claims.json"


def _print_event(kind: str, text: str) -> None:
    labels = {"tool_call": "-> ", "tool_result": "<- ", "denied": "!! ", "text": "   ", "result": "== "}
    print(f"  {labels.get(kind, '   ')}{text}")


def _print_run(result) -> None:
    print()
    print(f"Run finished: {result.subtype}  turns={result.num_turns}  cost=${result.cost_usd:.4f}")
    if result.decision:
        d = result.decision
        print(f"Decision: {d['decision']}  approved={d['approved_amount_usd']} USD  "
              f"escalate_to={d['escalate_to']}  flags={d['flags']}")
    else:
        print("No decision was saved for this claim.")
    if result.final_text:
        print()
        print("Summary for the reviewer:")
        print(result.final_text)


def cmd_seed(store: ClaimStore, args) -> int:
    claims = json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))
    added = skipped = 0
    for c in claims:
        if (store.inbox / f"{c['id']}.json").exists():
            skipped += 1
            continue
        store.submit({k: c.get(k) for k in ("employee", "expense_date", "category", "vendor",
                                            "amount", "currency", "receipt", "pre_approval", "description")},
                     claim_id=c["id"], submitted_at=c["submitted_at"])
        added += 1
    print(f"Seeded {added} claim(s); {skipped} already in the inbox.")
    return 0


def cmd_submit(store: ClaimStore, args) -> int:
    fields = {
        "employee": args.employee, "expense_date": args.expense_date, "category": args.category,
        "vendor": args.vendor, "amount": args.amount, "currency": args.currency,
        "receipt": args.receipt, "pre_approval": args.pre_approval, "description": args.description,
    }
    record = store.submit(fields)
    print(f"Saved claim {record['id']} to {store.inbox / (record['id'] + '.json')}")
    return 0


def cmd_list(store: ClaimStore, args) -> int:
    rows = store.list_claims(limit=200)
    if not rows:
        print("The inbox is empty. Run: python -m app.cli seed")
        return 0
    for r in rows:
        status = "decided" if r.has_decision else "not reviewed"
        print(f"{r.id:<12} {r.expense_date}  {r.employee:<16} {r.vendor:<24} "
              f"{r.amount:>10} {r.currency}  {status}")
    return 0


def cmd_show(store: ClaimStore, args) -> int:
    decision = store.get_decision(args.claim_id)
    if decision is None:
        print(f"No saved decision for {args.claim_id}.")
        return 1
    print(json.dumps(decision, indent=2, ensure_ascii=False))
    return 0


async def cmd_review(store: ClaimStore, args) -> int:
    from app.agent import ReviewAgent
    settings = Settings.from_env()
    agent = ReviewAgent(store, settings, on_event=_print_event)
    print(f"Reviewing {args.claim_id} with {settings.model} "
          f"(max {settings.max_turns} turns, ${settings.max_budget_usd:.2f} budget)")
    result = await agent.review(args.claim_id)
    _print_run(result)
    return 0 if not result.is_error else 2


async def cmd_ask(store: ClaimStore, args) -> int:
    from app.agent import ReviewAgent
    agent = ReviewAgent(store, Settings.from_env(), on_event=_print_event)
    result = await agent.follow_up(args.claim_id, args.question)
    _print_run(result)
    return 0 if not result.is_error else 2


async def cmd_chat(store: ClaimStore, args) -> int:
    from app.agent import ReviewAgent
    agent = ReviewAgent(store, Settings.from_env(), on_event=_print_event)
    print(f"Follow-up questions about {args.claim_id}. Press Enter on an empty line to stop.")
    while True:
        try:
            question = input("\nquestion> ").strip()
        except EOFError:
            break
        if not question:
            break
        result = await agent.follow_up(args.claim_id, question)
        _print_run(result)
    return 0


async def cmd_review_all(store: ClaimStore, args) -> int:
    from app.agent import ReviewAgent
    from app.results import export_results
    settings = Settings.from_env()
    agent = ReviewAgent(store, settings, on_event=_print_event)
    ids = sorted(s.id for s in store.list_claims(limit=200))
    if not ids:
        print("The inbox is empty. Run: python -m app.cli seed")
        return 1
    runs = []
    for claim_id in ids:
        print(f"\n=== {claim_id}")
        try:
            r = await agent.review(claim_id)
            runs.append({"claim_id": claim_id, "decision": r.decision, "subtype": r.subtype,
                         "num_turns": r.num_turns, "cost_usd": r.cost_usd})
            print(f"--> {r.decision['decision'] if r.decision else 'no decision saved'}")
        except Exception as exc:  # one bad claim must not stop the batch
            runs.append({"claim_id": claim_id, "decision": None, "error": str(exc)[:120]})
            print(f"--> error: {exc}")
    summary = export_results(runs, ROOT / "results")
    print(f"\nWrote decisions and {summary}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Expense claim review assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="load the sample claims into the inbox")

    s = sub.add_parser("submit", help="submit a new claim")
    s.add_argument("--employee", required=True)
    s.add_argument("--expense-date", required=True, help="YYYY-MM-DD")
    s.add_argument("--category", required=True)
    s.add_argument("--vendor", required=True)
    s.add_argument("--amount", required=True)
    s.add_argument("--currency", required=True)
    s.add_argument("--receipt", default="attached", choices=["attached", "missing"])
    s.add_argument("--pre-approval", default=None)
    s.add_argument("--description", default="")

    sub.add_parser("list", help="list claims")
    sub.add_parser("review-all", help="review every claim in the inbox and write results/")

    for name, help_text in (("show", "print the saved decision"),
                            ("review", "run the review agent"),
                            ("chat", "follow-up questions, one per line")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("claim_id")

    a = sub.add_parser("ask", help="one follow-up question")
    a.add_argument("claim_id")
    a.add_argument("question")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    store = ClaimStore(ROOT)
    try:
        if args.command == "seed":
            return cmd_seed(store, args)
        if args.command == "submit":
            return cmd_submit(store, args)
        if args.command == "list":
            return cmd_list(store, args)
        if args.command == "show":
            return cmd_show(store, args)
        if args.command == "review":
            return asyncio.run(cmd_review(store, args))
        if args.command == "review-all":
            return asyncio.run(cmd_review_all(store, args))
        if args.command == "ask":
            return asyncio.run(cmd_ask(store, args))
        if args.command == "chat":
            return asyncio.run(cmd_chat(store, args))
    except ValidationError as exc:
        print("The claim was not saved:")
        for problem in exc.problems:
            print(f"  - {problem}")
        return 1
    except (StoreError, ConfigError) as exc:
        print(f"Error: {exc}")
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
