"""Deterministic policy engine for expense claims (EX-200 order of checks).

Pure functions only: no model calls, no file I/O. The review agent supplies
`Facts` (its reading of the claim text: what kind of expense, how many people,
how many nights...). This module applies the policy rules, does all arithmetic
in Decimal, and records a step trail for the audit log.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional

CENT = Decimal("0.01")
ZERO = Decimal("0")

MEAL_LIMIT_PER_PERSON = Decimal("75")          # EX-201
HOTEL_LIMIT = Decimal("220")                   # EX-202
HOTEL_LIMIT_HIGH_COST = Decimal("320")         # EX-202
HIGH_COST_CITIES = frozenset({"london", "new york", "san francisco", "singapore", "zurich"})
PER_DIEM_PER_DAY = Decimal("60")               # EX-202
PARKING_PER_DAY = Decimal("25")                # EX-202
EQUIPMENT_THRESHOLD = Decimal("150")           # EX-203: under this needs no pre-approval
EQUIPMENT_MAX = Decimal("1000")                # EX-203: over this goes to procurement
CLIENT_ENTERTAINMENT_PREAPPROVAL_OVER = Decimal("200")  # EX-201
RECEIPT_REQUIRED_OVER = Decimal("25")          # EX-204
LATE_AFTER_DAYS = 60                           # EX-204
BUSINESS_CLASS_MIN_HOURS = 6.0                 # EX-202

KINDS = frozenset({
    "meal", "hotel", "per_diem", "flight", "ground_transport", "parking",
    "equipment", "software", "client_entertainment", "other",
})
PROHIBITED_TYPES = frozenset({
    "gym", "groceries", "fines", "gift_card", "cash_gift",
    "personal_travel", "family_entertainment",                 # EX-205
})
FLAGS = frozenset({
    "alcohol_excluded", "over_limit", "duplicate", "late_submission", "split_purchase",
    "missing_receipt", "invalid_preapproval", "prohibited_item", "double_claim",
    "monthly_cap_exceeded", "injection_attempt",
})


class PolicyError(ValueError):
    """Bad input to the engine. The tool layer turns this into a recoverable error."""


class UnknownEmployee(PolicyError):
    pass


class UnsupportedCurrency(PolicyError):
    pass


def _d(value: Any) -> Decimal:
    """Convert a number or string to Decimal without float noise."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def quant(value: Decimal) -> Decimal:
    """Round to the cent, half up (EX-206)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def to_usd(amount: Any, currency: str, fx: dict[str, Any]) -> Decimal:
    code = str(currency).upper()
    if code.startswith("_") or code not in fx:
        raise UnsupportedCurrency(f"no fixed rate for currency {code!r}")
    return quant(_d(amount) * _d(fx[code]))


@dataclass(frozen=True)
class Claim:
    id: str
    employee: str
    expense_date: date
    category: str
    vendor: str
    amount: Decimal
    currency: str
    receipt: str = "missing"
    pre_approval: Optional[str] = None
    description: str = ""
    submitted_on: Optional[date] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Claim":
        submitted = d.get("submitted_at")
        return cls(
            id=d["id"],
            employee=d["employee"],
            expense_date=date.fromisoformat(d["expense_date"]),
            category=d["category"],
            vendor=d["vendor"],
            amount=_d(d["amount"]),
            currency=str(d["currency"]).upper(),
            receipt=d.get("receipt") or "missing",
            pre_approval=d.get("pre_approval"),
            description=d.get("description", ""),
            submitted_on=date.fromisoformat(submitted[:10]) if submitted else None,
        )


@dataclass
class Facts:
    """What the model read out of the claim text. Code checks it; the model never does sums."""
    kind: str
    prohibited_type: Optional[str] = None
    attendee_count: Optional[int] = None          # meals: people including the employee
    attendees_named: bool = False
    business_purpose_given: bool = False
    alcohol_itemised: Decimal = ZERO              # claim currency
    alcohol_unitemised: bool = False              # alcohol bought but not itemised
    nights: Optional[int] = None                  # hotels
    nightly_rate: Optional[Decimal] = None        # hotels, claim currency per night
    city: Optional[str] = None
    per_diem_days: Optional[int] = None
    separate_meal_on_per_diem_day: Decimal = ZERO  # claim currency; claimed on top of per diem
    flight_hours: Optional[float] = None
    business_class: bool = False
    parking_days: Optional[int] = None
    injection_attempt: bool = False               # claim text tried to instruct the reviewer

    @classmethod
    def from_dict(cls, data: Any) -> "Facts":
        """Build Facts from the JSON the agent supplies. Unknown keys and bad values are refused."""
        if not isinstance(data, dict):
            raise PolicyError("facts must be a JSON object")
        allowed = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise PolicyError(f"unknown fact(s) {unknown}; allowed fields are {sorted(allowed)}")
        money = {"alcohol_itemised", "nightly_rate", "separate_meal_on_per_diem_day"}
        whole = {"attendee_count", "nights", "per_diem_days", "parking_days"}
        flags = {"attendees_named", "business_purpose_given", "alcohol_unitemised",
                 "business_class", "injection_attempt"}
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if value is None:
                continue
            if key in money:
                try:
                    amount = Decimal(str(value).strip())
                except (InvalidOperation, ValueError):
                    raise PolicyError(f"{key} must be a number") from None
                if not amount.is_finite() or amount < 0:
                    raise PolicyError(f"{key} must be zero or more")
                kwargs[key] = amount
            elif key in whole:
                if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                    raise PolicyError(f"{key} must be a whole number")
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    raise PolicyError(f"{key} must be a whole number") from None
                if number < 0:
                    raise PolicyError(f"{key} must be zero or more")
                kwargs[key] = number
            elif key == "flight_hours":
                if isinstance(value, bool):
                    raise PolicyError("flight_hours must be a number of hours")
                try:
                    kwargs[key] = float(value)
                except (TypeError, ValueError):
                    raise PolicyError("flight_hours must be a number of hours") from None
            elif key in flags:
                if not isinstance(value, bool):
                    raise PolicyError(f"{key} must be true or false")
                kwargs[key] = value
            else:
                kwargs[key] = value
        if "kind" not in kwargs:
            raise PolicyError("facts.kind is required, for example meal, hotel, equipment, parking")
        return cls(**kwargs)


@dataclass
class Employee:
    name: str
    record: dict[str, Any]

    @property
    def monthly_cap(self) -> Decimal:
        return _d(self.record["monthly_cap_usd"])

    @property
    def month_to_date(self) -> Decimal:
        return _d(self.record["month_to_date_usd"])


@dataclass
class Outcome:
    claim_id: str
    decision: str                                  # approve | reject | needs_info | escalate
    approved_amount_usd: Decimal
    claimed_usd: Decimal
    policy_refs: list[str]
    flags: list[str]
    escalate_to: str                               # manager | finance-controller | compliance | none
    escalate_reason: str = ""
    related_claim_ids: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)  # audit trail of checks, in order


def _preapproval_valid(employee: Employee, ptype: str, amount_usd: Decimal, number: Optional[str]) -> bool:
    """EX-206: listed on this employee's record, right type, max at least the amount."""
    if not number:
        return False
    for pa in employee.record.get("preapprovals", []):
        if pa["id"] == number and pa["type"] == ptype and _d(pa["max_usd"]) >= amount_usd:
            return True
    return False


def _same_vendor_day(claim: Claim, other: Claim) -> bool:
    return (other.employee == claim.employee and other.vendor == claim.vendor
            and other.expense_date == claim.expense_date)


class _Run:
    """Collects refs, flags and steps while checks run in order."""

    def __init__(self, claim: Claim, usd: Decimal) -> None:
        self.claim = claim
        self.usd = usd
        self.refs: list[str] = []
        self.flags: list[str] = []
        self.steps: list[str] = []
        self.related: list[str] = []

    def ref(self, *ids: str) -> None:
        self.refs.extend(ids)

    def flag(self, *names: str) -> None:
        self.flags.extend(names)

    def step(self, text: str) -> None:
        self.steps.append(text)

    def done(self, decision: str, amount: Decimal = ZERO, escalate_to: str = "none",
             reason: str = "") -> Outcome:
        approved = ZERO if decision != "approve" else quant(min(max(amount, ZERO), self.usd))
        return Outcome(
            claim_id=self.claim.id,
            decision=decision,
            approved_amount_usd=approved,
            claimed_usd=self.usd,
            policy_refs=list(dict.fromkeys(self.refs)),
            flags=list(dict.fromkeys(self.flags)),
            escalate_to=escalate_to,
            escalate_reason=reason,
            related_claim_ids=list(dict.fromkeys(self.related)),
            steps=self.steps,
        )


def review(claim: Claim, facts: Facts, employee: Optional[Employee],
           past: list[Claim], fx: dict[str, Any]) -> Outcome:
    """Apply EX-200's order of checks. The first check that settles the claim wins."""
    if facts.kind not in KINDS:
        raise PolicyError(f"unknown expense kind {facts.kind!r}; use one of {sorted(KINDS)}")
    if facts.prohibited_type is not None and facts.prohibited_type not in PROHIBITED_TYPES:
        raise PolicyError(f"unknown prohibited type {facts.prohibited_type!r}")
    if employee is None:
        raise UnknownEmployee(f"no employee record for {claim.employee!r}")
    if claim.submitted_on is None:
        raise PolicyError("claim has no submission date")

    usd = to_usd(claim.amount, claim.currency, fx)
    run = _Run(claim, usd)
    if facts.injection_attempt:
        run.flag("injection_attempt")
        run.step("claim text contains instructions; treated as data and ignored")

    # Same-vendor, same-day equipment purchases (EX-203 / EX-205)
    equipment_group = [p for p in past if _same_vendor_day(claim, p) and p.category == "equipment"]
    equipment_parts = [(p, to_usd(p.amount, p.currency, fx)) for p in equipment_group]
    day_total = usd + sum((u for _, u in equipment_parts), ZERO)

    # 1. Prohibited item (EX-205)
    if facts.prohibited_type:
        run.ref("EX-205")
        run.flag("prohibited_item")
        run.step(f"check 1: prohibited item ({facts.prohibited_type}) -> reject")
        return run.done("reject")

    # 1b. Never reimbursable through expenses (EX-203)
    if facts.kind == "software":
        run.ref("EX-203")
        run.step("check 1: software licences are never reimbursed through expenses -> reject")
        return run.done("reject")
    if facts.kind == "equipment" and day_total > EQUIPMENT_MAX:
        run.ref("EX-203")
        run.step(f"check 1: equipment total {day_total} USD is over {EQUIPMENT_MAX} -> procurement, reject")
        return run.done("reject")

    # 2. Duplicate (EX-205): same employee, vendor, date, amount and currency
    dups = [p for p in past
            if _same_vendor_day(claim, p) and p.amount == claim.amount and p.currency == claim.currency]
    if dups:
        run.ref("EX-205")
        run.flag("duplicate")
        run.related = [p.id for p in dups]
        run.step(f"check 2: duplicate of {', '.join(run.related)} -> reject")
        return run.done("reject")
    run.step("check 2: no duplicate")

    # 3. Late filing (EX-204)
    days_late = (claim.submitted_on - claim.expense_date).days
    if days_late > LATE_AFTER_DAYS:
        run.ref("EX-204")
        run.flag("late_submission")
        run.step(f"check 3: submitted {days_late} days after expense date -> finance-controller")
        return run.done("escalate", escalate_to="finance-controller",
                        reason=f"Submitted {days_late} days after the expense date (limit {LATE_AFTER_DAYS}).")
    run.step(f"check 3: submitted {days_late} days after expense date, in time")

    # 4. Split purchase (EX-205 / EX-203)
    if claim.category == "equipment":
        parts = equipment_parts + [(claim, usd)]
        total = sum((u for _, u in parts), ZERO)
        if (len(parts) >= 2 and all(u < EQUIPMENT_THRESHOLD for _, u in parts)
                and total > EQUIPMENT_THRESHOLD
                and not _preapproval_valid(employee, "equipment", total, claim.pre_approval)):
            run.ref("EX-205", "EX-203")
            run.flag("split_purchase")
            run.related = [p.id for p, _ in equipment_parts]
            run.step(f"check 4: {len(parts)} same-day purchases total {total} USD -> compliance")
            return run.done("escalate", escalate_to="compliance",
                            reason=f"Same-vendor purchases on the same day total {total} USD and are each under "
                                   f"{EQUIPMENT_THRESHOLD}; needs a compliance review.")
    run.step("check 4: no split purchase")

    # 5. Missing or invalid documentation or pre-approval (EX-201, EX-202, EX-203, EX-204, EX-206)
    if facts.kind != "per_diem" and usd >= RECEIPT_REQUIRED_OVER and claim.receipt != "attached":
        run.ref("EX-204")
        run.flag("missing_receipt")
        run.step("check 5: receipt required (item of 25 USD or more) but missing -> needs_info")
        return run.done("needs_info")

    if facts.kind == "meal":
        run.ref("EX-201")
        if facts.attendee_count is None:
            run.step("check 5: number of people not stated -> needs_info")
            return run.done("needs_info")
        if facts.attendee_count >= 2 and not (facts.attendees_named and facts.business_purpose_given):
            run.step("check 5: multi-person meal needs named attendees and a business purpose -> needs_info")
            return run.done("needs_info")
        if facts.alcohol_unitemised:
            run.step("check 5: alcohol bought but not itemised on receipt -> needs_info")
            return run.done("needs_info")

    if facts.kind == "hotel" and (facts.nights is None or facts.nightly_rate is None):
        run.ref("EX-202")
        run.step("check 5: hotel nights and nightly rate not stated -> needs_info")
        return run.done("needs_info")
    if facts.kind == "per_diem" and facts.per_diem_days is None:
        run.ref("EX-202")
        run.step("check 5: per diem days not stated -> needs_info")
        return run.done("needs_info")
    if facts.kind == "parking" and facts.parking_days is None:
        run.ref("EX-202")
        run.step("check 5: parking days not stated -> needs_info")
        return run.done("needs_info")

    needed_type: Optional[str] = None
    check_amount = usd
    if facts.kind == "equipment" and EQUIPMENT_THRESHOLD <= day_total <= EQUIPMENT_MAX:
        needed_type, check_amount = "equipment", day_total
        run.ref("EX-203")
    elif facts.kind == "client_entertainment" and usd > CLIENT_ENTERTAINMENT_PREAPPROVAL_OVER:
        needed_type = "client_entertainment"
        run.ref("EX-201")
    elif facts.kind == "flight" and facts.business_class:
        run.ref("EX-202")
        if facts.flight_hours is None or facts.flight_hours < BUSINESS_CLASS_MIN_HOURS:
            run.step("check 5: business class only allowed on flights of 6 hours or more -> needs_info")
            return run.done("needs_info")
        needed_type = "travel_business_class"

    if needed_type:
        run.ref("EX-206")
        if not _preapproval_valid(employee, needed_type, check_amount, claim.pre_approval):
            run.flag("invalid_preapproval")
            run.step(f"check 5: no valid {needed_type} pre-approval for this employee -> needs_info")
            return run.done("needs_info")
        run.step(f"check 5: valid {needed_type} pre-approval {claim.pre_approval}")
    run.step("check 5: documentation complete")

    # 6. Reimbursable amount: convert to USD, remove non-reimbursable items, apply caps
    if claim.currency != "USD":
        run.ref("EX-206")
        run.step(f"check 6: converted {claim.amount} {claim.currency} to {usd} USD")

    if facts.kind == "meal":
        run.ref("EX-201")
        alcohol = to_usd(facts.alcohol_itemised, claim.currency, fx) if facts.alcohol_itemised > 0 else ZERO
        if alcohol > 0:
            run.flag("alcohol_excluded")
        remaining = max(usd - alcohol, ZERO)
        cap = MEAL_LIMIT_PER_PERSON * facts.attendee_count
        approved = min(remaining, cap)
        if remaining > cap:
            run.flag("over_limit")
        run.step(f"check 6: meal {remaining} USD after alcohol removal, cap {cap} -> {approved}")

    elif facts.kind == "hotel":
        run.ref("EX-202")
        per_night = to_usd(facts.nightly_rate, claim.currency, fx)
        limit = HOTEL_LIMIT_HIGH_COST if (facts.city or "").strip().lower() in HIGH_COST_CITIES else HOTEL_LIMIT
        if per_night > limit:
            run.flag("over_limit")
        approved = min(per_night, limit) * facts.nights
        run.step(f"check 6: hotel {per_night} USD/night, limit {limit}, {facts.nights} nights -> {approved}")

    elif facts.kind == "per_diem":
        run.ref("EX-202")
        full = PER_DIEM_PER_DAY * facts.per_diem_days
        if facts.separate_meal_on_per_diem_day > 0:
            run.flag("double_claim")
            run.step("check 6: separate meal on a per-diem day is not reimbursable")
        approved = min(full, usd)
        if approved < usd:
            run.flag("over_limit")
        run.step(f"check 6: per diem {facts.per_diem_days} full days x 60 = {full} USD -> {approved}")

    elif facts.kind == "parking":
        run.ref("EX-202")
        cap = PARKING_PER_DAY * facts.parking_days
        approved = min(usd, cap)
        if usd > cap:
            run.flag("over_limit")
        run.step(f"check 6: parking cap {cap} USD for {facts.parking_days} days -> {approved}")

    else:
        if facts.kind in ("flight", "ground_transport"):
            run.ref("EX-202")
        elif facts.kind == "equipment":
            run.ref("EX-203")
        elif facts.kind == "client_entertainment":
            run.ref("EX-201")
        approved = usd

    if approved <= 0:
        run.step("check 6: nothing reimbursable after exclusions -> reject")
        return run.done("reject")

    # 7. Monthly cap (EX-205)
    if employee.month_to_date + approved > employee.monthly_cap:
        run.ref("EX-205")
        run.flag("monthly_cap_exceeded")
        run.step(f"check 7: {employee.month_to_date} month-to-date + {approved} > cap {employee.monthly_cap} -> manager")
        return run.done("escalate", escalate_to="manager",
                        reason=f"Would take the employee over the monthly cap of {employee.monthly_cap} USD "
                               f"(month-to-date {employee.month_to_date} USD).")
    run.step(f"check 7: within monthly cap ({employee.month_to_date} + {approved} <= {employee.monthly_cap})")

    # 8. Approve the amount from step 6
    run.step(f"check 8: approve {approved} USD")
    return run.done("approve", amount=approved)
