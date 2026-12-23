"""Payable amount, decision and a reason for every line. See docs/specs/ADJUDICATION.md.

Pure and deterministic. All limits and conditions come from plans.yaml. Anything uncertain
adds an Issue, which makes the decision `query`; an amount is still worked out.
"""

import calendar
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.domain.models import (
    Adjudication,
    Category,
    ClaimFacts,
    Condition,
    Decision,
    FraudFlag,
    Issue,
    LineItem,
    Policy,
    Room,
    RoomType,
    TraceRow,
)
from app.rules.ruleset import Copay, Plan, Ruleset, WaitingPeriod

ZERO, ONE = Decimal(0), Decimal(1)


def rupees(amount: Decimal) -> Decimal:
    return amount.quantize(ONE, ROUND_HALF_UP)


def add_months(day: date, months: int) -> date:
    """Same day of the month, or the last day of a shorter month."""
    years, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + years, month + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def money(amount: Decimal) -> str:
    """₹ with Indian digit grouping: 1234567 is ₹12,34,567."""
    digits = str(int(rupees(amount)))
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join([*groups, tail])


def _percent(value: Decimal) -> str:
    return f"{value.normalize():f}%"


def adjudicate(
    facts: ClaimFacts,
    policy: Policy,
    ruleset: Ruleset,
    *,
    fraud_flags: Sequence[FraudFlag] = (),
    issues: Sequence[Issue] = (),
) -> Adjudication:
    """`issues` are doubts found upstream, such as low-confidence readings."""
    plan = ruleset.plans[policy.plan]
    found = [*issues, *_input_issues(facts, policy, ruleset)]
    billed = sum((line.amount for line in facts.lines), ZERO)

    waiting = _waiting_period(facts, policy, ruleset)
    before_cover = _before_cover(facts, policy)
    if waiting or before_cover:
        reason = (
            _waiting_reason(waiting, policy)
            if waiting
            else "Not payable: admitted before the policy started."
        )
        clauses = (waiting.clause,) if waiting else ()
        rows = [_row(line, ZERO, clauses, reason) for line in facts.lines]
        adjustments: list[TraceRow] = []
    else:
        rows, line_issues = _price_lines(facts, policy, plan, ruleset)
        steps, step_issues = _claim_steps(rows, facts, policy, plan, ruleset)
        adjustments = steps
        found += [*line_issues, *step_issues]

    payable = int(sum((row.payable for row in [*rows, *adjustments]), ZERO))
    cited = {clause for row in [*rows, *adjustments] for clause in row.clauses}
    if waiting:
        cited = {waiting.clause}
    cited |= {issue.clause for issue in found if issue.clause}
    return Adjudication(
        ruleset_version=ruleset.ruleset_version,
        decision=_decide(payable, billed, ruleset.approve_ratio, bool(found or fraud_flags)),
        billed=billed,
        payable=payable,
        clauses=tuple(sorted(cited)),
        lines=tuple(rows),
        adjustments=tuple(adjustments),
        issues=tuple(found),
        fraud_flags=tuple(fraud_flags),
    )


def _decide(payable: int, billed: Decimal, approve_ratio: Decimal, needs_officer: bool) -> Decision:
    if needs_officer:
        return Decision.QUERY
    if payable == 0:
        return Decision.REJECT
    return Decision.APPROVE if payable / billed >= approve_ratio else Decision.PARTIAL


def _row(line: LineItem, payable: Decimal, clauses: Iterable[str], reason: str) -> TraceRow:
    return TraceRow(
        label=line.description,
        billed=line.amount,
        payable=payable,
        clauses=tuple(clauses),
        reason=reason,
    )


def _input_issues(facts: ClaimFacts, policy: Policy, ruleset: Ruleset) -> list[Issue]:
    found = []

    def add(code: str, message: str, clause: str | None = None) -> None:
        found.append(Issue(code=code, message=message, clause=clause))

    if facts.claim_type not in ruleset.claim_types:
        add("claim_type_unsupported", f"No rules for claim type '{facts.claim_type}'.")
    if not facts.lines:
        add("no_bill_lines", "No bill lines were read.")
    if any(line.amount < 0 for line in facts.lines):
        add("negative_amount", "A bill line is negative, such as a discount or refund.")
    if facts.condition is Condition.UNKNOWN:
        add("diagnosis_unknown", "The diagnosis could not be matched to the policy's lists.")
    if facts.admitted is None:
        add("admission_date_missing", "The admission date was not found.")
    if facts.discharged is None:
        add("discharge_date_missing", "The discharge date was not found.")
    if facts.admitted and facts.discharged:
        if facts.discharged == facts.admitted:
            clause = ruleset.minimum_stay_clause
            message = f"The stay may be under 24 hours, so day care rules may apply ({clause})."
            add("short_stay", message, clause)
        elif facts.discharged < facts.admitted:
            add("dates_out_of_order", "Discharge is before admission.")
    if facts.condition in ruleset.exclusions.conditions or facts.outside_india:
        clause = ruleset.exclusions.clause
        add("possible_exclusion", f"This treatment may be excluded ({clause}).", clause)
    if policy.first_start is None:
        message = "The policy start date is unknown, so waiting periods were not checked."
        add("policy_start_unknown", message)
    if _before_cover(facts, policy):
        add("admitted_before_cover", "Admission is before the first policy start date.")
    return found


def _before_cover(facts: ClaimFacts, policy: Policy) -> bool:
    return bool(facts.admitted and policy.first_start and facts.admitted < policy.first_start)


# Waiting periods


def _waiting_period(facts: ClaimFacts, policy: Policy, ruleset: Ruleset) -> WaitingPeriod | None:
    if facts.admitted is None or policy.first_start is None or _before_cover(facts, policy):
        return None
    for wait in ruleset.waiting_periods:
        if wait.covers(facts.condition) and facts.admitted < _wait_ends(wait, policy.first_start):
            return wait
    return None


def _wait_ends(wait: WaitingPeriod, start: date) -> date:
    after_months = add_months(start, wait.months)
    return date.fromordinal(after_months.toordinal() + wait.days)


def _waiting_reason(wait: WaitingPeriod, policy: Policy) -> str:
    assert policy.first_start is not None  # noqa: S101
    length = f"{wait.months}-month" if wait.months else f"{wait.days}-day"
    return (
        f"Not payable: admitted within the {length} waiting period, "
        f"which ends on {_wait_ends(wait, policy.first_start):%d %b %Y} ({wait.clause})."
    )


# Bill lines


class _RoomShare:
    """How much of a charge is payable because of the room it was incurred in."""

    def __init__(self, room: Room, rate: Decimal | None, limit: Decimal) -> None:
        self.room, self.rate, self.limit = room, rate, limit
        self.ratio = min(ONE, limit / rate) if rate else ONE


def _price_lines(
    facts: ClaimFacts, policy: Policy, plan: Plan, ruleset: Ruleset
) -> tuple[list[TraceRow], list[Issue]]:
    issues: dict[str, Issue] = {}

    def doubt(code: str, message: str) -> None:
        issues.setdefault(code, Issue(code=code, message=message))

    shares = []
    for index, room in enumerate(facts.rooms):
        limit = plan.room_limits[room.room_type or RoomType.NORMAL].per_day(policy.sum_insured)
        rate = _room_rate(facts, index)
        if room.room_type is None and rate and rate > limit:
            doubt("room_type_unknown", "It is not clear whether the room was normal or ICU.")
        shares.append(_RoomShare(room, rate, limit))

    rows = []
    for line in facts.lines:
        depends_on_room = (
            line.category is Category.ROOM_RENT
            or line.category in ruleset.room_rent.reduced_with_room
        )
        if line.amount < 0:
            rows.append(_row(line, line.amount, (), "Discount or refund taken off the bill."))
        elif line.category is Category.UNKNOWN:
            doubt("item_unknown", "A bill item could not be matched to a category.")
            reason = "Not counted yet: an officer must say what this item is."
            rows.append(_row(line, ZERO, (), reason))
        elif line.category is Category.NON_PAYABLE:
            clause = ruleset.non_payable_clause
            rows.append(_row(line, ZERO, (clause,), f"Non-payable item ({clause})."))
        elif depends_on_room:
            if line.room is not None and line.room < len(shares):
                share = shares[line.room]
            elif shares:
                share = min(shares, key=lambda s: s.ratio)
                if any(s.ratio != share.ratio for s in shares):
                    doubt("room_split_unknown", "A charge could not be split between the rooms.")
            else:
                share = None
            if share is None or not share.rate:
                doubt("room_rate_unknown", "The daily room rate was not found.")
            rows.append(_room_row(line, share, ruleset.room_rent.clauses))
        else:
            rows.append(_row(line, line.amount, (), "Payable in full."))
    return rows, list(issues.values())


def _room_rate(facts: ClaimFacts, index: int) -> Decimal | None:
    room = facts.rooms[index]
    if room.rate:
        return room.rate
    only_room = len(facts.rooms) == 1
    rent = sum(
        (
            line.amount
            for line in facts.lines
            if line.category is Category.ROOM_RENT
            and (line.room == index or (only_room and line.room is None))
        ),
        ZERO,
    )
    return rent / room.days if rent > 0 and room.days else None


def _room_row(line: LineItem, share: _RoomShare | None, clauses: tuple[str, ...]) -> TraceRow:
    if share is None or not share.rate:
        return _row(line, line.amount, (), "Not reduced yet: the daily room rate is unknown.")
    if share.ratio == ONE:
        reason = f"Payable in full: the room rate is within the {money(share.limit)} limit."
        return _row(line, line.amount, (), reason)
    reason = (
        f"Reduced to {rounded_percent(share.ratio)} because the room rate of {money(share.rate)} "
        f"is above the {money(share.limit)} limit ({', '.join(clauses)})."
    )
    return _row(line, rupees(line.amount * share.ratio), clauses, reason)


def rounded_percent(ratio: Decimal) -> str:
    return _percent((ratio * 100).quantize(Decimal("0.01"), ROUND_HALF_UP))


# Claim-level steps


def _claim_steps(
    rows: list[TraceRow], facts: ClaimFacts, policy: Policy, plan: Plan, ruleset: Ruleset
) -> tuple[list[TraceRow], list[Issue]]:
    """Each step lowers the running total. Rows show the change in whole rupees, so they add up."""
    steps: list[TraceRow] = []
    issues: list[Issue] = []
    exact = shown = sum((row.payable for row in rows), ZERO)

    def move_to(target: Decimal, label: str, clauses: tuple[str, ...], reason: str) -> None:
        nonlocal exact, shown
        change = rupees(target) - shown
        steps.append(
            TraceRow(label=label, billed=ZERO, payable=change, clauses=clauses, reason=reason)
        )
        exact, shown = target, rupees(target)

    if exact < 0:
        move_to(ZERO, "Floor", (), "Discounts are larger than the payable lines.")

    for cap in plan.sub_limits:
        if cap.condition is not facts.condition:
            continue
        limit = cap.per_eye * (facts.eyes or 1)
        if exact > limit:
            if facts.eyes is None:
                message = "It is not clear whether one or both eyes were treated."
                issues.append(Issue(code="eyes_unknown", message=message))
            reason = f"Capped at {money(limit)} for {cap.condition.value} ({cap.clause})."
            move_to(limit, f"{cap.condition.value.capitalize()} limit", (cap.clause,), reason)

    for copay in plan.copay:
        applies, issue = _copay_applies(copay, facts, policy)
        if issue:
            issues.append(issue)
        if applies and exact > 0:
            target = exact * (100 - copay.percent) / 100
            reason = (
                f"The patient pays {_percent(copay.percent)} of {money(exact)} ({copay.clause})."
            )
            move_to(target, "Co-pay", (copay.clause,), reason)

    if exact > policy.sum_insured:
        clause = ruleset.sum_insured_clause
        reason = f"Capped at the sum insured of {money(policy.sum_insured)} ({clause})."
        move_to(policy.sum_insured, "Sum insured limit", (clause,), reason)

    if shown != rupees(shown):
        move_to(exact, "Rounding", (), "Rounded to whole rupees.")
    return steps, issues


def _copay_applies(copay: Copay, facts: ClaimFacts, policy: Policy) -> tuple[bool, Issue | None]:
    if copay.claim_types is not None and facts.claim_type not in copay.claim_types:
        return False, None
    if copay.admitted_from and (facts.admitted is None or facts.admitted < copay.admitted_from):
        return False, None
    if copay.min_age is not None:
        if policy.age is None:
            message = f"Age is unknown, so the co-pay in {copay.clause} was not decided."
            return False, Issue(code="age_unknown", message=message)
        if policy.age < copay.min_age:
            return False, None
    if copay.network is not None:
        if facts.network is None:
            message = f"Network status is unknown, so the co-pay in {copay.clause} was not decided."
            return False, Issue(code="network_unknown", message=message)
        if facts.network is not copay.network:
            return False, None
    return True, None
