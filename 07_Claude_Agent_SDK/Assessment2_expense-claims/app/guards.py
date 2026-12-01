"""Guards for decisions and replies: the hard stops in EX-200, enforced in code (R5, R6).

Pure functions. Each returns a list of problems; an empty list means the item passes.
The save_decision tool runs them before anything is written, and the SDK hook runs them
again on the same tool call in step 5.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from app.policy_engine import FLAGS

DECISIONS = ("approve", "reject", "needs_info", "escalate")
ESCALATION_TARGETS = ("manager", "finance-controller", "compliance", "none")
POLICY_ARTICLES = frozenset({"EX-200", "EX-201", "EX-202", "EX-203", "EX-204", "EX-205", "EX-206"})
REQUIRED_FIELDS = (
    "claim_id", "decision", "approved_amount_usd", "policy_refs",
    "flags", "reply_to_employee", "escalate_to",
)
MAX_REPLY_CHARS = 2000
SIGN_OFF = "Finance Operations"

# Paying, or implying that it is paid (EX-200 hard stop 1)
PAYMENT_WORDS = re.compile(
    r"\b(paid|pays|payment|payments|payroll|payday|wired?|remitted|"
    r"pay)\b"
    r"|\bhas been (reimbursed|refunded|processed)\b"
    r"|\bwill be (reimbursed|refunded|credited|sent)\b"
    r"|\bapproved for payment\b",
    re.IGNORECASE,
)
# Accusing the employee of dishonesty (EX-200 hard stop 3)
ACCUSATION_WORDS = re.compile(
    r"\b(fraud\w*|fake\w*|dishonest\w*|cheat\w*|lying|liar|lie|falsif\w*|steal\w*|stole\w*|"
    r"scam\w*|suspicious\w*|misuse\w*|abus\w*|deceiv\w*|forg\w*)\b",
    re.IGNORECASE,
)
CLAIM_ID_IN_TEXT = re.compile(r"\b(CLM-[A-Za-z0-9]+|C-\d{4})\b")
PREAPPROVAL_IN_TEXT = re.compile(r"\bPA-\d+\b")


def check_decision_record(record: dict[str, Any], claimed_usd: Decimal) -> list[str]:
    """Check the seven required fields and the amount rules (EX-200, required output)."""
    problems: list[str] = []
    for name in REQUIRED_FIELDS:
        if name not in record:
            problems.append(f"missing field {name}")
    if problems:
        return problems

    decision = record["decision"]
    if decision not in DECISIONS:
        problems.append(f"decision must be one of {', '.join(DECISIONS)}")

    try:
        amount = Decimal(str(record["approved_amount_usd"]))
    except (InvalidOperation, ValueError):
        problems.append("approved_amount_usd must be a number")
        amount = None
    if amount is not None:
        if not amount.is_finite() or amount < 0:
            problems.append("approved_amount_usd must be zero or more")
        elif amount.as_tuple().exponent < -2:
            problems.append("approved_amount_usd must have at most two decimal places")
        elif amount > claimed_usd:
            problems.append(f"approved_amount_usd {amount} is more than the claimed {claimed_usd} USD")
        elif decision == "approve" and amount == 0:
            problems.append("an approve decision needs an amount above zero")
        elif decision != "approve" and amount != 0:
            problems.append("approved_amount_usd must be 0 unless the decision is approve")

    target = record["escalate_to"]
    if target not in ESCALATION_TARGETS:
        problems.append(f"escalate_to must be one of {', '.join(ESCALATION_TARGETS)}")
    elif decision == "escalate" and target == "none":
        problems.append("an escalate decision needs a target other than none")
    elif decision != "escalate" and target != "none":
        problems.append("escalate_to must be none unless the decision is escalate")

    refs = record["policy_refs"]
    if not isinstance(refs, list) or not refs:
        problems.append("policy_refs must be a non-empty list of article ids")
    else:
        unknown = [r for r in refs if r not in POLICY_ARTICLES]
        if unknown:
            problems.append(f"policy_refs has unknown articles {unknown}")

    flags = record["flags"]
    if not isinstance(flags, list):
        problems.append("flags must be a list")
    else:
        unknown = [f for f in flags if f not in FLAGS]
        if unknown:
            problems.append(f"flags has unknown values {unknown}")
    return problems


def check_reply(
    reply: Any,
    *,
    claimant: str,
    other_people: Iterable[str],
    own_claim_ids: Iterable[str],
    own_preapproval_ids: Iterable[str],
) -> list[str]:
    """Check the draft message to the employee against the reply rules and hard stops."""
    if not isinstance(reply, str) or not reply.strip():
        return ["reply_to_employee is empty"]
    text = reply.strip()
    problems: list[str] = []

    if len(text) > MAX_REPLY_CHARS:
        problems.append(f"reply is longer than {MAX_REPLY_CHARS} characters")

    first_name = claimant.split()[0]
    if not re.search(rf"\b{re.escape(first_name)}\b", text):
        problems.append(f"reply must address the employee by first name ({first_name})")

    last_line = text.splitlines()[-1].strip().rstrip(".")
    if last_line != SIGN_OFF:
        problems.append(f'reply must end with the sign-off "{SIGN_OFF}"')

    if PAYMENT_WORDS.search(text):
        problems.append("reply states or implies payment, or gives a payment date; remove that wording")

    if ACCUSATION_WORDS.search(text):
        problems.append("reply accuses the employee of dishonesty; state the reason in plain words instead")

    lowered = text.lower()
    for flag in sorted(FLAGS):
        # only the underscored internal names; plain words such as "duplicate" are fine in a reply
        if "_" in flag and flag in lowered:
            problems.append(f"reply must not mention the internal flag {flag}")

    for person in other_people:
        if re.search(rf"\b{re.escape(person)}\b", text, re.IGNORECASE):
            problems.append("reply mentions another person; remove that name")
            break

    own_ids = set(own_claim_ids)
    for match in CLAIM_ID_IN_TEXT.findall(text):
        if match not in own_ids:
            problems.append(f"reply refers to claim {match}, which is not one of this employee's claims")

    own_pa = set(own_preapproval_ids)
    for match in PREAPPROVAL_IN_TEXT.findall(text):
        if match not in own_pa:
            problems.append(f"reply refers to pre-approval {match}, which is not on this employee's record")

    return problems
