"""The change request of December 2026: day care, and a co-pay outside the network."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.db.models import DocType
from app.domain.models import Category, ClaimType, Condition, Decision, Issue
from app.extraction import labels
from app.extraction.ocr import Box, PageText, Word
from app.rules.catalog import condition, item_category
from app.rules.engine import adjudicate
from app.rules.ruleset import latest_ruleset, ruleset_for, rulesets
from tests.unit.test_rules_engine import FAMILY, SENIOR, check_invariants, facts, line, policy, room
from tools.evals import CASES, differences, work_out

OLD, NEW = rulesets()


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_case(case: dict[str, Any]) -> None:
    assert differences(case, work_out(case)) == {}


@pytest.mark.parametrize(
    ("admitted", "version"),
    [
        (date(2020, 1, 1), "2026.1"),
        (date(2026, 12, 31), "2026.1"),
        (date(2027, 1, 1), "2027.1"),
        (date(2030, 1, 1), "2027.1"),
    ],
)
def test_the_version_follows_the_admission_date(admitted: date, version: str) -> None:
    assert ruleset_for(admitted).ruleset_version == version


def test_versions_agree_on_plans_and_limits() -> None:
    """Only the two changes differ. Plan names and wordings are read from the newest version."""
    assert latest_ruleset() is NEW
    assert OLD.plans.keys() == NEW.plans.keys()
    for name, old in OLD.plans.items():
        new = NEW.plans[name]
        assert new.model_copy(update={"copay": ()}) == old.model_copy(update={"copay": ()})
        same = [c.model_copy(update={"why": ""}) for c in new.copay if c.network is None]
        assert same == list(old.copay)
    own = {"ruleset_version", "effective_from", "claim_types", "max_copay_percent", "plans"}
    assert OLD.model_dump(exclude=own) == NEW.model_dump(exclude=own)


def in_2027(*lines: Any, **changes: Any) -> Any:
    stay = {"admitted": date(2027, 1, 5), "discharged": date(2027, 1, 6), "network": True}
    return facts(*lines, **stay | changes)


def test_the_reasons_name_the_type_and_the_percentages() -> None:
    f = in_2027(line(Category.PHARMACY, 50000), network=False)
    result = adjudicate(f, policy(SENIOR), NEW)
    assert result.reason == "Inpatient claim. ₹35,000 of ₹50,000 is payable."
    assert result.adjustments[0].reason == (
        "The patient pays 30% of ₹50,000: 20% under this plan (6.1) plus 15% for treatment "
        "outside the Starr Health network (1.2), limited to 30% in total."
    )
    alone = adjudicate(f, policy(FAMILY), NEW)
    assert alone.adjustments[0].reason == (
        "The patient pays 15% of ₹50,000 for treatment outside the Starr Health network (1.2)."
    )
    old = adjudicate(facts(line(Category.PHARMACY, 50000)), policy(SENIOR), OLD)
    assert old.adjustments[0].reason == "The patient pays 20% of ₹50,000 (6.1)."


def test_day_care_reasons() -> None:
    same_day = in_2027(line(Category.ROOM_RENT, 9000), discharged=date(2027, 1, 5))
    result = adjudicate(same_day, policy(), NEW)
    assert result.reason == (
        "Day-care claim: admission and discharge are on the same date. ₹9,000 of ₹9,000 is payable."
    )
    assert "day care" in result.lines[0].reason
    said = adjudicate(in_2027(says_day_care=True, condition=Condition.UNKNOWN), policy(), NEW)
    assert said.reason == (
        "Day-care claim: the discharge summary says so. "
        "An officer has to look at it before anything is paid."
    )


def test_the_room_does_not_matter_for_day_care() -> None:
    """Neither a missing rate, nor a type, nor a doubtful reading of them stops the claim."""
    doubt = Issue(code="low_confidence_room", message="The room could not be read.")
    lines = line(Category.ROOM_RENT, 9000), line(Category.OT, 5000)
    for rooms in (
        (),
        (room(None, None, None),),
        (room(50000, 1, None),),
        (room(50000), room(1000)),
    ):
        f = in_2027(*lines, rooms=rooms, says_day_care=True)
        result = adjudicate(f, policy(), NEW, issues=[doubt])
        check_invariants(f, result)
        assert (result.decision, result.payable) == (Decision.APPROVE, 14000)
    f = in_2027(*lines, rooms=(room(None, None, None),))
    assert adjudicate(f, policy(), NEW, issues=[doubt]).decision is Decision.QUERY


def test_the_sum_insured_still_caps_after_the_copay() -> None:
    f = in_2027(line(Category.PHARMACY, 200000), network=False)
    result = adjudicate(f, policy(sum_insured=Decimal(100000)), NEW)
    assert (result.payable, result.clauses) == (100000, ("1.2", "1.3"))


def test_an_unread_admission_date_is_never_day_care_by_date() -> None:
    result = adjudicate(in_2027(admitted=None, discharged=None), policy(), NEW)
    assert (result.claim_type, result.decision) == (ClaimType.INPATIENT, Decision.QUERY)


@pytest.mark.parametrize(
    ("printed", "known"),
    [
        ("Cataract - Day Care", Condition.CATARACT),
        ("Cataract (day-care surgery)", Condition.CATARACT),
        ("Lithotripsy", Condition.KIDNEY_STONES),
        ("Haemodialysis", Condition.OTHER_ILLNESS),
        ("UPPER GI ENDOSCOPY", Condition.OTHER_ILLNESS),
        ("Day care", Condition.UNKNOWN),
    ],
)
def test_day_care_treatments_are_known(printed: str, known: Condition) -> None:
    assert condition(printed) is known


def test_day_care_bed_is_room_rent() -> None:
    assert item_category("Day-care charges") is Category.ROOM_RENT


@pytest.mark.parametrize(("nights", "issues"), [(0, []), (1, []), (2, ["day_care_long_stay"])])
def test_day_care_with_several_nights_goes_to_an_officer(nights: int, issues: list[str]) -> None:
    """The summary and the dates cannot both be right. The amount follows the summary."""
    f = in_2027(
        line(Category.ROOM_RENT, 9000), discharged=date(2027, 1, 5 + nights), says_day_care=True
    )
    result = adjudicate(f, policy(), NEW)
    assert (result.claim_type, result.payable) == (ClaimType.DAYCARE, 9000)
    assert [issue.code for issue in result.issues] == issues


@pytest.mark.parametrize(
    ("printed", "day_care"),
    [
        ("Admitted for day care", True),
        ("DAY-CARE PROCEDURE", True),
        ("Type of admission: Daycare", True),
        ("Day \N{EN DASH} care surgery done", True),
        ("This was not a day care procedure", False),
        ("Non-day-care admission", False),
        ("Take care. Review after 1 day", False),
        ("Seen every day, careful watch kept", False),
        ("Treated and recovered well", False),
    ],
)
def test_day_care_wording(printed: str, day_care: bool) -> None:
    summary = page("Discharge Summary", "Diagnosis: Cataract", printed)
    assert ("day_care" in labels.read("p", summary, DocType.DISCHARGE).fields) is day_care
    bill = page("Final Bill", printed)
    assert "day_care" not in labels.read("p", bill, DocType.BILL).fields


def page(*lines: str) -> PageText:
    words = [
        Word(word, Box(100 + 90 * i, 100 + 60 * n, 180 + 90 * i, 130 + 60 * n), 0.99, n)
        for n, text in enumerate(lines)
        for i, word in enumerate(text.split())
    ]
    return PageText(tuple(words), 0, 0.0)
