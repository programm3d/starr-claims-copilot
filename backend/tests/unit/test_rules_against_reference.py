"""The engine must equal reference/rules_reference.py on all 60 transcribed claims."""

import importlib.util
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.domain.models import ClaimFacts, FraudFlag, LineItem, Policy, Room, RoomType
from app.rules.catalog import condition, item_category
from app.rules.engine import adjudicate
from app.rules.ruleset import ruleset_for

REPO = Path(__file__).resolve().parents[3]
CLAIMS: dict[str, Any] = json.loads(
    (REPO / "fixtures" / "transcribed_claims.json").read_text("utf-8")
)
GOLD: dict[str, Any] = {
    g["claim_id"]: g
    for g in json.loads(
        (REPO / "1797832538736-starr_claims_v1" / "gold_set_20.json").read_text("utf-8")
    )
}


def load_reference() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "rules_reference", REPO / "reference" / "rules_reference.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REFERENCE = load_reference()


def to_facts(claim: dict[str, Any], **more: Any) -> ClaimFacts:
    bill = claim["bill"]
    admitted = date.fromisoformat(bill["admitted"])
    discharged = date.fromisoformat(bill["discharged"])
    if discharged < admitted:
        discharged = admitted + timedelta(days=bill["room_days"])
    return ClaimFacts(
        lines=tuple(
            LineItem(
                description=row["item"],
                category=item_category(row["item"]),
                amount=Decimal(row["amount"]),
            )
            for row in bill["lines"]
        ),
        rooms=(
            Room(
                room_type=RoomType(bill["room_type"].lower()),
                rate=Decimal(bill["room_rate"]),
                days=bill["room_days"],
            ),
        ),
        admitted=admitted,
        discharged=discharged,
        condition=condition(claim["discharge"]["diagnosis"]),
        **more,
    )


# Days from policy start to admission: long past every wait, then around both boundaries.
@pytest.mark.parametrize("days_covered", [3000, 731, 730, 729, 400, 31, 30, 29, 5, 0])
@pytest.mark.parametrize("claim_id", CLAIMS)
def test_equals_reference(claim_id: str, days_covered: int) -> None:
    claim = CLAIMS[claim_id]
    start = date.fromisoformat(claim["bill"]["admitted"]) - timedelta(days=days_covered)
    member = {
        "plan": claim["id_card"]["plan"],
        "age": claim["bill"]["age"],
        "sum_insured": claim["id_card"]["sum_insured"],
        "first_policy_start": start.isoformat(),
    }
    expected = REFERENCE.adjudicate(claim_id, CLAIMS, member)
    actual = adjudicate(
        to_facts(claim),
        Policy(
            plan=member["plan"],
            age=member["age"],
            sum_insured=Decimal(member["sum_insured"]),
            first_start=start,
        ),
        ruleset_for(date.fromisoformat(claim["bill"]["admitted"])),
        fraud_flags=[FraudFlag(flag) for flag in expected["fraud_flags"]],
    )
    assert (actual.decision, actual.payable, list(actual.clauses), actual.billed) == (
        expected["decision"],
        expected["payable_amount"],
        expected["policy_clauses"],
        expected["total_billed"],
    )
    assert actual.issues == ()
    assert sum(r.payable for r in [*actual.lines, *actual.adjustments]) == actual.payable
    if claim_id in GOLD and days_covered == 3000:
        gold = GOLD[claim_id]
        assert (actual.decision, actual.payable, list(actual.clauses)) == (
            gold["decision"],
            gold["payable_amount"],
            gold["policy_clauses"],
        )


CORE: dict[str, Any] = json.loads((REPO / "fixtures" / "core_policies.json").read_text("utf-8"))


def test_real_member_records_keep_gold_exact_and_reject_only_waiting_periods() -> None:
    rules = ruleset_for(date(2026, 12, 31))
    rejected = {}
    for claim_id, claim in CLAIMS.items():
        record = CORE[claim["policy_number"]]
        member = {
            "plan": rules.plan_for_core_code(record["Plan"]),
            "age": int(record["Age"]),
            "sum_insured": int(record["SumInsured"]),
            "first_policy_start": record["FirstPolicyStartDate"],
        }
        assert member["plan"] == claim["id_card"]["plan"]
        expected = REFERENCE.adjudicate(claim_id, CLAIMS, member)
        actual = adjudicate(
            to_facts(claim),
            Policy(
                plan=member["plan"],
                age=member["age"],
                sum_insured=Decimal(member["sum_insured"]),
                first_start=date.fromisoformat(member["first_policy_start"]),
            ),
            rules,
            fraud_flags=[FraudFlag(flag) for flag in expected["fraud_flags"]],
        )
        got = (actual.decision, actual.payable, list(actual.clauses))
        assert got == (expected["decision"], expected["payable_amount"], expected["policy_clauses"])
        if claim_id in GOLD:
            gold = GOLD[claim_id]
            assert got == (gold["decision"], gold["payable_amount"], gold["policy_clauses"])
        if actual.decision == "reject":
            rejected[claim_id] = actual.clauses
    assert len(rejected) == 9
    assert set(rejected.values()) == {("3.2",)}


def moved(claim: dict[str, Any], days: int, **stay: Any) -> dict[str, Any]:
    """The same claim, admitted later."""

    def later(part: dict[str, Any]) -> dict[str, Any]:
        dates = {
            key: (date.fromisoformat(part[key]) + timedelta(days=days)).isoformat()
            for key in ("admitted", "discharged")
        }
        return part | dates

    return claim | {"bill": later(claim["bill"]), "discharge": later(claim["discharge"]) | stay}


@pytest.mark.parametrize("day_care", [False, True])
@pytest.mark.parametrize("network", [True, False, None])
def test_change_request_equals_reference_on_every_claim(
    network: bool | None, day_care: bool
) -> None:
    """All 60 claims, admitted 60 days later: some still in 2026, the others in 2027."""
    seen = set()
    for claim_id, original in CLAIMS.items():
        claim = moved(original, 60, day_care=day_care)
        admitted = date.fromisoformat(claim["bill"]["admitted"])
        member = {
            "plan": claim["id_card"]["plan"],
            "age": claim["bill"]["age"],
            "sum_insured": claim["id_card"]["sum_insured"],
            "first_policy_start": "2024-12-20",
            "network": network,
        }
        expected = REFERENCE.adjudicate(claim_id, CLAIMS | {claim_id: claim}, member)
        actual = adjudicate(
            to_facts(claim, network=network, says_day_care=day_care),
            Policy(
                plan=member["plan"],
                age=member["age"],
                sum_insured=Decimal(member["sum_insured"]),
                first_start=date(2024, 12, 20),
            ),
            ruleset_for(admitted),
            fraud_flags=[FraudFlag(flag) for flag in expected["fraud_flags"]],
        )
        assert (actual.claim_type, actual.decision, actual.payable, list(actual.clauses)) == (
            expected["claim_type"],
            expected["decision"],
            expected["payable_amount"],
            expected["policy_clauses"],
        ), claim_id
        seen.add((actual.ruleset_version, actual.claim_type.value))
    new = "daycare" if day_care else "inpatient"
    assert seen == {("2026.1", "inpatient"), ("2027.1", new)}
