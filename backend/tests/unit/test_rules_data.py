import re

import pytest
from pydantic import ValidationError

from app.domain.models import Category, Condition
from app.rules.catalog import condition, item_category
from app.rules.clauses import clause
from app.rules.ruleset import Limit, rulesets
from tools import build_clauses

PLANS = rulesets()[0].plans


def test_clauses_file_matches_the_policy_pdfs() -> None:
    assert build_clauses.OUTPUT.read_text("utf-8") == build_clauses.render()


@pytest.mark.parametrize("plan", PLANS)
def test_every_clause_is_present(plan: str) -> None:
    wanted = "1.1 1.2 1.3 2.1 3.1 3.2 4.1 4.2 4.3 5.1 5.2 6.1 7.1 7.2 7.3 7.4".split()
    for number in wanted:
        assert len(clause(plan, number).text) > 15
    assert set(build_clauses.build()[PLANS[plan].wording]) == set(wanted)


def numbers(plan: str, number: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*", clause(plan, number).text)}


@pytest.mark.parametrize("name", PLANS)
def test_plan_numbers_appear_in_the_wording(name: str) -> None:
    plan = PLANS[name]
    for limit in plan.room_limits.values():
        assert str(limit.amount or limit.percent) in numbers(name, "4.1")
    for cap in plan.sub_limits:
        assert str(cap.per_eye) in numbers(name, cap.clause)
    for copay in plan.copay:
        assert str(copay.percent) in numbers(name, copay.clause)
        if copay.min_age:
            assert str(copay.min_age) in numbers(name, copay.clause)
    if not plan.copay:
        assert clause(name, "6.1").text == "No co-payment applies."


def test_non_payables_are_exactly_the_eight_in_clause_5_1() -> None:
    listed = clause("Starr Smart Health", "5.1").text.split("not payable: ")[1].rstrip(".")
    names = listed.split(", ")
    assert len(names) == 8
    assert all(item_category(name) is Category.NON_PAYABLE for name in names)


def test_names_ignore_case_and_punctuation() -> None:
    assert item_category("  O.T. CHARGES ") is Category.OT
    assert item_category("room-rent") is Category.ROOM_RENT
    assert condition("KIDNEY  STONES.") is Condition.KIDNEY_STONES


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("Nursing care", Category.NURSING),
        ("Drugs and medicines", Category.PHARMACY),
        ("Drugs & Medicines", Category.PHARMACY),
        ("Lab and imaging", Category.DIAGNOSTICS),
        ("Theatre charges", Category.OT),
        ("Surgeon's fee", Category.SURGEON),
        ("ICU charges", Category.ROOM_RENT),
        ("Surgical gloves", Category.NON_PAYABLE),
        ("Attendant's meals", Category.NON_PAYABLE),
        ("Surgeon professional charges", Category.SURGEON),
        ("Operation theatre rent", Category.OT),
        ("Rent", Category.UNKNOWN),
        ("Equipment rent", Category.UNKNOWN),
        ("Laboratoryinvestigations", Category.DIAGNOSTICS),
        ("Room rent and boarding", Category.ROOM_RENT),
        ("Nursing and RMO charges", Category.NURSING),
        ("Pathology and radiology", Category.DIAGNOSTICS),
        ("Pharmacy and consumables issued", Category.PHARMACY),
        ("Surgical disposables", Category.CONSUMABLES),
        ("Anaesthesia professional fee", Category.ANAESTHETIST),
        # Two groups that are paid differently, or a word that is not known.
        ("Pharmacy and gloves", Category.UNKNOWN),
        ("OT medicines", Category.UNKNOWN),
        ("Room rent and nursing", Category.UNKNOWN),
        ("Non medical consumables", Category.UNKNOWN),
        ("Nursing home registration", Category.UNKNOWN),
        ("Pharmacy return", Category.UNKNOWN),
        ("Surgical charges", Category.UNKNOWN),
        ("Attendant nursing", Category.UNKNOWN),
        ("Surgery package", Category.UNKNOWN),
        ("Cot charges", Category.UNKNOWN),
        # Not in the policy's list and not clearly one of its groups: for an officer.
        ("Registration charges", Category.UNKNOWN),
        ("Miscellaneous charges", Category.UNKNOWN),
        ("Package charges", Category.UNKNOWN),
        ("Hospital charges", Category.UNKNOWN),
    ],
)
def test_other_names_of_items(name: str, category: Category) -> None:
    assert item_category(name) is category


def test_unlisted_names_are_unknown() -> None:
    assert item_category("Robotic assistance") is Category.UNKNOWN
    assert condition("ACL repair") is Condition.UNKNOWN


@pytest.mark.parametrize("bad", [{}, {"amount": 1, "percent": 1}])
def test_limit_needs_exactly_one_form(bad: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        Limit.model_validate(bad)
