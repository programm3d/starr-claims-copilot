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
from app.rules.ruleset import current_ruleset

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


def to_facts(claim: dict[str, Any]) -> ClaimFacts:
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
        current_ruleset(),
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
    rules = current_ruleset()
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
