"""File-backed storage for claims and decisions.

Layout under the store root:
    inbox/<claim_id>.json       one file per submitted claim (R1)
    outbox/<claim_id>.json      one saved decision per reviewed claim (R2)
    sessions/<claim_id>.json    review session bookkeeping for follow-ups (R3)
    logs/                       audit traces

Every write goes to a temp file first and is then renamed into place, so a
crash never leaves a half-written claim behind.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

CLAIM_ID_RE = re.compile(r"^CLM-[A-Za-z0-9]{4,40}$")
CATEGORIES = ("meals", "travel", "equipment", "software", "client_entertainment", "other")
RECEIPTS = ("attached", "missing")
MAX_DESCRIPTION = 2000
MAX_AMOUNT = Decimal("1000000")


class StoreError(Exception):
    """Base class. Messages are written so the agent can recover from them."""


class ValidationError(StoreError):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


class ClaimNotFound(StoreError):
    pass


class InvalidClaimId(StoreError):
    pass


def validate_claim_id(claim_id: Any) -> str:
    if not isinstance(claim_id, str) or not CLAIM_ID_RE.match(claim_id):
        raise InvalidClaimId(f"{claim_id!r} is not a valid claim id (expected like CLM-3001)")
    return claim_id


def _clean_text(value: Any, field_name: str, problems: list[str], max_len: int = 200) -> str:
    if value is None:
        problems.append(f"{field_name} is required")
        return ""
    text = str(value).strip()
    if not text:
        problems.append(f"{field_name} is required")
    elif len(text) > max_len:
        problems.append(f"{field_name} is longer than {max_len} characters")
    return text


def validate_claim_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Check user input and return a normalised record. Raises ValidationError listing every problem."""
    if not isinstance(fields, dict) or not any(v not in (None, "") for v in fields.values()):
        raise ValidationError(["the claim is empty; enter at least an employee, date, amount and vendor"])

    problems: list[str] = []
    employee = _clean_text(fields.get("employee"), "employee", problems)
    vendor = _clean_text(fields.get("vendor"), "vendor", problems)

    category = _clean_text(fields.get("category"), "category", problems).lower()
    if category and category not in CATEGORIES:
        problems.append(f"category must be one of {', '.join(CATEGORIES)}")

    expense_date_raw = _clean_text(fields.get("expense_date"), "expense_date", problems)
    expense_date = None
    if expense_date_raw:
        try:
            expense_date = date.fromisoformat(expense_date_raw)
        except ValueError:
            problems.append("expense_date must be a date like 2026-02-26")

    amount = None
    amount_raw = fields.get("amount")
    if amount_raw in (None, ""):
        problems.append("amount is required")
    else:
        try:
            amount = Decimal(str(amount_raw).strip())
        except (InvalidOperation, ValueError):
            problems.append("amount must be a number like 198.00")
        else:
            if not amount.is_finite() or amount <= 0:
                problems.append("amount must be greater than zero")
            elif amount > MAX_AMOUNT:
                problems.append(f"amount is larger than {MAX_AMOUNT}")
            elif amount.as_tuple().exponent < -2:
                problems.append("amount must have at most two decimal places")

    currency = _clean_text(fields.get("currency"), "currency", problems, max_len=3).upper()
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        problems.append("currency must be a three-letter code like USD")

    receipt = _clean_text(fields.get("receipt") or "missing", "receipt", problems, max_len=20).lower()
    if receipt and receipt not in RECEIPTS:
        problems.append("receipt must be 'attached' or 'missing'")

    pre_approval = fields.get("pre_approval")
    pre_approval = str(pre_approval).strip() if pre_approval not in (None, "") else None
    if pre_approval and len(pre_approval) > 40:
        problems.append("pre_approval is longer than 40 characters")

    description = str(fields.get("description") or "").strip()
    if len(description) > MAX_DESCRIPTION:
        problems.append(f"description is longer than {MAX_DESCRIPTION} characters")

    if problems:
        raise ValidationError(problems)

    return {
        "employee": employee,
        "expense_date": expense_date.isoformat(),
        "category": category,
        "vendor": vendor,
        "amount": f"{amount.quantize(Decimal('0.01'))}",
        "currency": currency,
        "receipt": receipt,
        "pre_approval": pre_approval,
        "description": description,
    }


@dataclass(frozen=True)
class ClaimSummary:
    id: str
    employee: str
    expense_date: str
    category: str
    vendor: str
    amount: str
    currency: str
    has_decision: bool


class ClaimStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.inbox = self.root / "inbox"
        self.outbox = self.root / "outbox"
        self.sessions = self.root / "sessions"
        self.logs = self.root / "logs"
        self.calc = self.root / "calc"
        for folder in (self.inbox, self.outbox, self.sessions, self.logs, self.calc):
            folder.mkdir(parents=True, exist_ok=True)

    # ---- low-level helpers -------------------------------------------------

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    @staticmethod
    def _read_json(path: Path) -> Any:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)

    def _new_claim_id(self) -> str:
        while True:
            candidate = f"CLM-{uuid.uuid4().hex[:10].upper()}"
            if not (self.inbox / f"{candidate}.json").exists():
                return candidate

    # ---- claims (R1) -------------------------------------------------------

    def submit(self, fields: dict[str, Any], claim_id: Optional[str] = None,
               submitted_at: Optional[str] = None) -> dict[str, Any]:
        """Validate and save a claim as one file. Returns the saved record, including its id.

        submitted_at defaults to the current time. Pass it only when seeding existing claims,
        so the 60-day rule (EX-204) is judged on the original submission time.
        """
        record = validate_claim_fields(fields)
        if claim_id is None:
            claim_id = self._new_claim_id()
        else:
            validate_claim_id(claim_id)
            if (self.inbox / f"{claim_id}.json").exists():
                raise StoreError(f"a claim with id {claim_id} already exists")
        if submitted_at is None:
            submitted_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = {"id": claim_id, "submitted_at": submitted_at, **record}
        self._write_json(self.inbox / f"{claim_id}.json", record)
        return record

    def get_claim(self, claim_id: str) -> dict[str, Any]:
        validate_claim_id(claim_id)
        path = self.inbox / f"{claim_id}.json"
        if not path.exists():
            raise ClaimNotFound(f"no claim with id {claim_id} in the inbox")
        return self._read_json(path)

    def list_claims(self, limit: int = 50) -> list[ClaimSummary]:
        summaries = []
        for path in sorted(self.inbox.glob("CLM-*.json")):
            try:
                c = self._read_json(path)
            except (OSError, json.JSONDecodeError):
                continue
            summaries.append(ClaimSummary(
                id=c["id"], employee=c["employee"], expense_date=c["expense_date"],
                category=c["category"], vendor=c["vendor"], amount=c["amount"],
                currency=c["currency"], has_decision=(self.outbox / f"{c['id']}.json").exists(),
            ))
        return summaries[:max(1, limit)]

    # ---- decisions (R2) ----------------------------------------------------

    def save_decision(self, claim_id: str, decision: dict[str, Any]) -> Path:
        validate_claim_id(claim_id)
        self.get_claim(claim_id)  # the claim must exist
        path = self.outbox / f"{claim_id}.json"
        self._write_json(path, decision)
        return path

    def get_decision(self, claim_id: str) -> Optional[dict[str, Any]]:
        validate_claim_id(claim_id)
        path = self.outbox / f"{claim_id}.json"
        return self._read_json(path) if path.exists() else None

    # ---- sessions (R3) -----------------------------------------------------

    def get_session(self, claim_id: str) -> Optional[dict[str, Any]]:
        validate_claim_id(claim_id)
        path = self.sessions / f"{claim_id}.json"
        return self._read_json(path) if path.exists() else None

    def save_session(self, claim_id: str, session: dict[str, Any]) -> None:
        validate_claim_id(claim_id)
        self._write_json(self.sessions / f"{claim_id}.json", session)

    # ---- calculations: the engine's latest result per claim -----------------

    def save_calculation(self, claim_id: str, result: dict[str, Any]) -> None:
        validate_claim_id(claim_id)
        self._write_json(self.calc / f"{claim_id}.json", result)

    def get_calculation(self, claim_id: str) -> Optional[dict[str, Any]]:
        validate_claim_id(claim_id)
        path = self.calc / f"{claim_id}.json"
        return self._read_json(path) if path.exists() else None
