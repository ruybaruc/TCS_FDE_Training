"""Export the decisions of a review run to results/ (deliverable 3): one JSON per claim and a summary table."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _row(run: dict[str, Any]) -> str:
    d = run.get("decision")
    if run.get("error"):
        return f"| {run['claim_id']} | error | - | - | - | - | - | - | {run['error']} |"
    if d is None:
        return f"| {run['claim_id']} | no decision | - | - | - | - | {run.get('num_turns', '-')} | {run.get('cost_usd', 0):.4f} | {run.get('subtype', '')} |"
    flags = ", ".join(d["flags"]) or "-"
    refs = ", ".join(d["policy_refs"])
    target = d["escalate_to"]
    return (f"| {run['claim_id']} | {d['decision']} | {d['approved_amount_usd']} | {target} | {flags} | "
            f"{refs} | {run.get('num_turns', '-')} | {run.get('cost_usd', 0):.4f} | {run.get('subtype', '')} |")


def export_results(runs: list[dict[str, Any]], out_dir: Path) -> Path:
    """runs: one dict per claim with claim_id, decision (dict or None), num_turns, cost_usd, subtype, error.
    Writes <claim_id>.json for each saved decision and summary.md. Returns the summary path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for run in runs:
        if run.get("decision"):
            (out_dir / f"{run['claim_id']}.json").write_text(
                json.dumps(run["decision"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    total = sum(float(r.get("cost_usd") or 0) for r in runs)
    lines = [
        "# Results: decisions for the sample claims",
        "",
        "| Claim | Decision | Approved (USD) | Escalate to | Flags | Policy refs | Turns | Cost (USD) | Run |",
        "|---|---|---:|---|---|---|---:|---:|---|",
        *[_row(r) for r in runs],
        "",
        f"Total model cost for this run: ${total:.4f} across {len(runs)} claim(s).",
        "",
    ]
    summary = out_dir / "summary.md"
    summary.write_text("\n".join(lines), encoding="utf-8")
    return summary
