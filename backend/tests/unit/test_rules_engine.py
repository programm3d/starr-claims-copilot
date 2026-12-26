"""Edge cases from docs/specs/ADJUDICATION.md."""

import random
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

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
)
from app.domain.money import rupees
from app.rules.engine import add_months, adjudicate
from app.rules.ruleset import Copay, rulesets

SMART, FAMILY, SENIOR = "Starr Smart Health", "Starr Family Floater", "Starr Senior Care"
RULES = rulesets()[0]
"""Today's rules. For the version from 2027 see test_change_request.py."""


def line(category: Category, amount: int | str, room: int | None = None) -> LineItem:
    return LineItem(
        description=category.value, category=category, amount=Decimal(amount), room=room
    )


def room(rate: int | None, days: int | None = 4, kind: RoomType | None = RoomType.NORMAL) -> Room:
    return Room(room_type=kind, rate=None if rate is None else Decimal(rate), days=days)


def facts(*lines: LineItem, **changes: Any) -> ClaimFacts:
    values: dict[str, Any] = {
        "lines": lines or (line(Category.PHARMACY, 1000),),
        "rooms": (room(1000),),
        "admitted": date(2026, 10, 14),
        "discharged": date(2026, 10, 18),
        "condition": Condition.OTHER_ILLNESS,
    }
    return ClaimFacts(**(values | changes))


def policy(plan: str = FAMILY, **changes: Any) -> Policy:
    values: dict[str, Any] = {
        "plan": plan,
        "age": 40,
        "sum_insured": Decimal(500000),
        "first_start": date(2020, 1, 1),
    }
    return Policy(**(values | changes))


def run(f: ClaimFacts, p: Policy | None = None, **kwargs: Any) -> Adjudication:
    result = adjudicate(f, p or policy(), RULES, **kwargs)
    check_invariants(f, result)
    return result


def check_invariants(f: ClaimFacts, result: Adjudication) -> None:
    rows = [*result.lines, *result.adjustments]
    assert sum(r.payable for r in rows) == result.payable
    assert sum(r.billed for r in rows) == result.billed
    assert len(result.lines) == len(f.lines)
    assert all(r.reason for r in rows)
    assert 0 <= result.payable <= max(rupees(result.billed), Decimal(0))


def codes(result: Adjudication) -> set[str]:
    return {issue.code for issue in result.issues}


# Worked example in the spec


def test_clm010_line_by_line() -> None:
    result = run(
        facts(
            line(Category.ROOM_RENT, 43200),
            line(Category.NURSING, 3200),
            line(Category.DOCTOR_VISIT, 4800),
            line(Category.PHARMACY, 15700),
            line(Category.NON_PAYABLE, 1200),
            rooms=(room(10800),),
        )
    )
    assert [r.payable for r in result.lines] == [24000, 1778, 2667, 15700, 0]
    assert (result.payable, result.decision) == (44145, Decision.PARTIAL)
    assert result.clauses == ("4.1", "4.2", "5.1")
    assert "55.56%" in result.lines[0].reason
    assert "₹10,800" in result.lines[0].reason


# Waiting periods


@pytest.mark.parametrize(
    ("start", "admitted", "decision"),
    [
        (date(2024, 10, 14), date(2026, 10, 13), Decision.REJECT),
        (date(2024, 10, 14), date(2026, 10, 14), Decision.APPROVE),
        (date(2024, 2, 29), date(2026, 2, 27), Decision.REJECT),
        (date(2024, 2, 29), date(2026, 2, 28), Decision.APPROVE),
    ],
)
def test_24_months(start: date, admitted: date, decision: Decision) -> None:
    result = run(
        facts(admitted=admitted, discharged=date(2026, 12, 1), condition=Condition.INGUINAL_HERNIA),
        policy(first_start=start),
    )
    assert result.decision is decision
    if decision is Decision.REJECT:
        assert (result.payable, result.clauses) == (0, ("3.2",))
        assert "3.2" in result.lines[0].clauses


@pytest.mark.parametrize(("day", "decision"), [(30, Decision.REJECT), (31, Decision.APPROVE)])
def test_30_days(day: int, decision: Decision) -> None:
    # Started 1 October: the 30th is 29 days after, the 31st is 30 days after.
    result = run(
        facts(admitted=date(2026, 10, day), discharged=date(2026, 11, 5)),
        policy(first_start=date(2026, 10, 1)),
    )
    assert result.decision is decision


def test_accident_skips_initial_wait() -> None:
    result = run(facts(condition=Condition.ACCIDENT), policy(first_start=date(2026, 10, 10)))
    assert result.decision is Decision.APPROVE


def test_listed_treatment_within_30_days_cites_3_2_only() -> None:
    result = run(facts(condition=Condition.CATARACT), policy(first_start=date(2026, 10, 1)))
    assert result.clauses == ("3.2",)


def test_reject_drops_other_clauses() -> None:
    result = run(
        facts(
            line(Category.ROOM_RENT, 40000), line(Category.NON_PAYABLE, 100), rooms=(room(10000),)
        ),
        policy(SENIOR, first_start=date(2026, 10, 1)),
    )
    assert (result.decision, result.clauses) == (Decision.REJECT, ("3.1",))
    assert not result.adjustments


def test_admission_before_cover_goes_to_an_officer() -> None:
    result = run(facts(), policy(first_start=date(2026, 11, 1)))
    assert (result.decision, result.payable) == (Decision.QUERY, 0)
    assert "admitted_before_cover" in codes(result)


def test_unknown_start_date_goes_to_an_officer_with_an_amount() -> None:
    result = run(facts(), policy(first_start=None))
    assert (result.decision, result.payable) == (Decision.QUERY, 1000)
    assert "policy_start_unknown" in codes(result)


def test_add_months() -> None:
    assert add_months(date(2024, 2, 29), 24) == date(2026, 2, 28)
    assert add_months(date(2024, 12, 31), 2) == date(2025, 2, 28)
    assert add_months(date(2024, 11, 30), 24) == date(2026, 11, 30)


# Room rent


@pytest.mark.parametrize(
    ("plan", "kind", "limit"),
    [
        (SMART, RoomType.NORMAL, 5000),
        (SMART, RoomType.ICU, 10000),
        (FAMILY, RoomType.NORMAL, 6000),
        (FAMILY, RoomType.ICU, 12000),
        (SENIOR, RoomType.NORMAL, 5000),
        (SENIOR, RoomType.ICU, 10000),
    ],
)
def test_room_limits(plan: str, kind: RoomType, limit: int) -> None:
    at_limit = run(
        facts(line(Category.ROOM_RENT, limit), rooms=(room(limit, 1, kind),)), policy(plan)
    )
    assert at_limit.lines[0].payable == limit
    assert "4.1" not in at_limit.clauses
    double = run(
        facts(line(Category.ROOM_RENT, limit * 2), rooms=(room(limit * 2, 1, kind),)), policy(plan)
    )
    assert double.lines[0].payable == limit
    assert {"4.1", "4.2"} <= set(double.clauses)


@pytest.mark.parametrize(
    "category",
    [Category.PHARMACY, Category.IMPLANTS, Category.CONSUMABLES, Category.DIAGNOSTICS],
)
def test_lines_that_are_never_reduced(category: Category) -> None:
    assert run(facts(line(category, 999), rooms=(room(12000),))).payable == 999


def test_rate_is_worked_out_from_rent_and_days() -> None:
    result = run(facts(line(Category.ROOM_RENT, 48000), rooms=(room(None, 4),)))
    assert (result.payable, result.issues) == (24000, ())


@pytest.mark.parametrize("rooms", [(), (room(None, None),), (room(0, None),)])
def test_unknown_rate_goes_to_an_officer(rooms: tuple[Room, ...]) -> None:
    result = run(facts(line(Category.ROOM_RENT, 48000), rooms=rooms))
    assert result.decision is Decision.QUERY
    assert "room_rate_unknown" in codes(result)


def test_unknown_room_type_matters_only_above_the_normal_limit() -> None:
    low = run(facts(line(Category.ROOM_RENT, 6000), rooms=(room(6000, 1, None),)))
    assert low.decision is Decision.APPROVE
    high = run(facts(line(Category.ROOM_RENT, 8000), rooms=(room(8000, 1, None),)))
    assert (high.decision, high.payable) == (Decision.QUERY, 6000)
    assert "room_type_unknown" in codes(high)


def test_two_rooms_each_rent_uses_its_own_limit() -> None:
    rooms = (room(12000, 2), room(12000, 1, RoomType.ICU))
    result = run(
        facts(line(Category.ROOM_RENT, 24000, 0), line(Category.ROOM_RENT, 12000, 1), rooms=rooms)
    )
    assert [r.payable for r in result.lines] == [12000, 12000]
    assert result.decision is Decision.PARTIAL


def test_two_rooms_shared_charge_goes_to_an_officer_at_the_lower_ratio() -> None:
    rooms = (room(12000, 2), room(12000, 1, RoomType.ICU))
    result = run(
        facts(
            line(Category.ROOM_RENT, 24000, 0),
            line(Category.ROOM_RENT, 12000, 1),
            line(Category.NURSING, 1000),
            rooms=rooms,
        )
    )
    assert result.decision is Decision.QUERY
    assert result.lines[2].payable == 500
    assert "room_split_unknown" in codes(result)


def test_two_rooms_both_within_limits_need_no_split() -> None:
    rooms = (room(5000, 2), room(9000, 1, RoomType.ICU))
    result = run(facts(line(Category.NURSING, 1000), rooms=rooms))
    assert result.decision is Decision.APPROVE


# Cataract


def test_cataract_cap() -> None:
    below = run(facts(line(Category.SURGEON, 35000), condition=Condition.CATARACT))
    assert (below.payable, below.clauses) == (35000, ())
    above = run(facts(line(Category.SURGEON, 35001), condition=Condition.CATARACT))
    assert (above.payable, above.clauses) == (35000, ("4.3",))


def test_cataract_cap_is_per_eye() -> None:
    lines = (line(Category.SURGEON, 60000),)
    both = run(facts(*lines, condition=Condition.CATARACT, eyes=2))
    assert (both.payable, both.decision) == (60000, Decision.APPROVE)
    unclear = run(facts(*lines, condition=Condition.CATARACT, eyes=None))
    assert (unclear.payable, unclear.decision) == (35000, Decision.QUERY)
    small = run(facts(condition=Condition.CATARACT, eyes=None))
    assert small.decision is Decision.APPROVE


# Co-pay


@pytest.mark.parametrize(("age", "payable"), [(60, 1000), (61, 900), (62, 900)])
def test_smart_copay_starts_at_61(age: int, payable: int) -> None:
    result = run(facts(), policy(SMART, age=age))
    assert result.payable == payable
    assert ("6.1" in result.clauses) is (age >= 61)


def test_smart_copay_with_unknown_age_goes_to_an_officer() -> None:
    result = run(facts(), policy(SMART, age=None))
    assert "age_unknown" in codes(result)
    assert run(facts(), policy(FAMILY, age=None)).decision is Decision.APPROVE


def test_senior_copay_comes_after_the_cataract_cap() -> None:
    result = run(facts(line(Category.SURGEON, 90000), condition=Condition.CATARACT), policy(SENIOR))
    assert (result.payable, result.clauses) == (24000, ("4.3", "6.1"))


def test_copay_rules_are_data() -> None:
    """A new co-pay rule must need only an entry in the rules file. Percentages are added up."""
    extra = Copay(clause="6.2", percent=Decimal(50), network=False)
    plan = RULES.plans[SENIOR]
    plans = {SENIOR: plan.model_copy(update={"copay": (*plan.copay, extra)})}
    rules = RULES.model_copy(update={"plans": plans})
    outside = facts(network=False)
    assert adjudicate(outside, policy(SENIOR), rules).payable == 300
    capped = rules.model_copy(update={"max_copay_percent": Decimal(60)})
    assert adjudicate(outside, policy(SENIOR), capped).payable == 400
    assert adjudicate(facts(network=True), policy(SENIOR), rules).payable == 800
    unclear = adjudicate(facts(network=None), policy(SENIOR), rules)
    assert "network_unknown" in codes(unclear)


# Totals, rounding, decision


def test_sum_insured_caps_the_total() -> None:
    result = run(facts(line(Category.PHARMACY, 600000)))
    assert (result.payable, result.clauses) == (500000, ("1.3",))


def test_paise_are_rounded_once_and_the_trace_still_adds_up() -> None:
    result = run(facts(line(Category.PHARMACY, "10.25"), line(Category.PHARMACY, "10.25")))
    assert result.billed == Decimal("20.50")
    assert result.payable == 21


@pytest.mark.parametrize(
    ("non_payable", "decision"), [(50, Decision.APPROVE), (51, Decision.PARTIAL)]
)
def test_approve_ratio_boundary(non_payable: int, decision: Decision) -> None:
    f = facts(line(Category.PHARMACY, 1000 - non_payable), line(Category.NON_PAYABLE, non_payable))
    assert run(f).decision is decision


def test_only_non_payables_is_a_reject() -> None:
    result = run(facts(line(Category.NON_PAYABLE, 500)))
    assert (result.decision, result.clauses) == (Decision.REJECT, ("5.1",))


def test_fraud_flag_is_a_query_with_an_amount() -> None:
    result = run(facts(), fraud_flags=(FraudFlag.TOTAL_MISMATCH,))
    assert (result.decision, result.payable) == (Decision.QUERY, 1000)
    assert "7.4" not in result.clauses


def test_fraud_flag_beats_a_waiting_period_reject() -> None:
    result = run(
        facts(), policy(first_start=date(2026, 10, 1)), fraud_flags=(FraudFlag.DUPLICATE_BILL,)
    )
    assert (result.decision, result.payable) == (Decision.QUERY, 0)


def test_upstream_issue_is_a_query() -> None:
    issue = Issue(code="low_confidence_total", message="Readings differ.")
    assert run(facts(), issues=(issue,)).decision is Decision.QUERY


# Uncertain input


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"condition": Condition.UNKNOWN}, "diagnosis_unknown"),
        ({"admitted": None}, "admission_date_missing"),
        ({"discharged": None}, "discharge_date_missing"),
        ({"discharged": date(2026, 10, 14)}, "short_stay"),
        ({"condition": Condition.COSMETIC}, "possible_exclusion"),
        ({"condition": Condition.SELF_INFLICTED}, "possible_exclusion"),
        ({"outside_india": True}, "possible_exclusion"),
        ({"lines": ()}, "no_bill_lines"),
        ({"lines": (line(Category.UNKNOWN, 700),)}, "item_unknown"),
        ({"lines": (line(Category.PHARMACY, -5), line(Category.OT, 50))}, "negative_amount"),
    ],
)
def test_uncertain_input_goes_to_an_officer(changes: dict[str, Any], code: str) -> None:
    result = run(facts(**changes))
    assert result.decision is Decision.QUERY
    assert code in codes(result)


def test_exclusion_cites_5_2_and_short_stay_cites_1_1() -> None:
    assert "5.2" in run(facts(condition=Condition.COSMETIC)).clauses
    assert "1.1" in run(facts(discharged=date(2026, 10, 14))).clauses


def test_unknown_item_is_not_paid_until_an_officer_decides() -> None:
    result = run(facts(line(Category.PHARMACY, 1000), line(Category.UNKNOWN, 700)))
    assert result.billed == Decimal(1700)
    assert result.payable == 1000


def test_a_suggested_item_is_counted_but_an_officer_checks_it() -> None:
    aide = line(Category.NON_PAYABLE, 700).model_copy(update={"suggested": True})
    result = run(facts(line(Category.PHARMACY, 1000), aide))
    assert (result.payable, result.decision) == (1000, Decision.QUERY)
    assert codes(result) == {"item_suggested"}
    assert "5.1" in result.lines[1].clauses
    assert "suggested" in result.lines[1].reason
    assert "suggested" not in result.lines[0].reason


def test_unknown_plan_is_an_error() -> None:
    with pytest.raises(KeyError):
        adjudicate(facts(), policy("Starr Gold"), RULES)


# Properties, over random claims


def random_claim(rng: random.Random) -> tuple[ClaimFacts, Policy]:
    lines = tuple(
        line(rng.choice(list(Category)), rng.randrange(0, 90000))
        for _ in range(rng.randrange(1, 12))
    )
    f = facts(
        *lines,
        rooms=(room(rng.randrange(500, 30000), 3, rng.choice(list(RoomType))),),
        condition=rng.choice(list(Condition)),
    )
    p = policy(
        rng.choice(list(RULES.plans)),
        age=rng.randrange(1, 95),
        sum_insured=Decimal(rng.choice([100000, 300000, 1000000])),
        first_start=rng.choice([date(2020, 1, 1), date(2025, 6, 1), date(2026, 10, 1)]),
    )
    return f, p


@pytest.mark.parametrize("seed", range(300))
def test_properties(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311
    f, p = random_claim(rng)
    result = run(f, p)

    shuffled = list(f.lines)
    rng.shuffle(shuffled)
    again = run(f.model_copy(update={"lines": tuple(shuffled)}), p)
    assert (again.payable, again.decision, again.clauses) == (
        result.payable,
        result.decision,
        result.clauses,
    )

    dearer = f.rooms[0].model_copy(update={"rate": (f.rooms[0].rate or 0) + 5000})
    assert run(f.model_copy(update={"rooms": (dearer,)}), p).payable <= result.payable
