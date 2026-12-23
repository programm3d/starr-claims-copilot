"""Rules and false-alarm traps from docs/specs/FRAUD.md."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.domain.models import FraudFlag, Severity
from app.fraud.models import (
    BillReading,
    ClaimEvidence,
    FraudResult,
    IndexedBill,
    Reading,
    Source,
)
from app.fraud.signals import check, normalize_bill_no, same_person

T0 = datetime(2026, 12, 1, tzinfo=UTC)
BILL = Reading(
    source=Source.BILL,
    name="Rekha Bhatt",
    age=51,
    admitted=date(2026, 10, 14),
    discharged=date(2026, 10, 18),
)
DISCHARGE = BILL.model_copy(update={"source": Source.DISCHARGE})
ID_CARD = Reading(source=Source.ID_CARD, name="Rekha Bhatt", birth_year=1975)


def bill(**changes: Any) -> BillReading:
    values: dict[str, Any] = {
        "bill_no": "SUN/2026/91722",
        "line_total": Decimal(1000),
        "printed_total": Decimal(1000),
        "room_days": 4,
    }
    return BillReading(**(values | changes))


def seen(claim_id: str = "OTHER", days: int = -1, **changes: Any) -> IndexedBill:
    values: dict[str, Any] = {
        "claim_id": claim_id,
        "bill_no": "SUN/2026/91722",
        "received_at": T0 + timedelta(days=days),
    }
    return IndexedBill(**(values | changes))


def run(**changes: Any) -> FraudResult:
    values: dict[str, Any] = {
        "claim_id": "NEW",
        "policy_number": "STH1",
        "received_at": T0,
        "readings": (BILL, DISCHARGE, ID_CARD),
        "bills": (bill(),),
    }
    result = check(ClaimEvidence(**(values | changes)))
    flagged = {f.code for f in result.findings if f.severity is Severity.FLAG}
    assert flagged == set(result.flags)
    return result


def change(reading: Reading, **changes: Any) -> Reading:
    return reading.model_copy(update=changes)


def codes(result: FraudResult) -> set[str]:
    return {i.code for i in result.issues} | {f.code for f in result.findings}


def test_clean_claim() -> None:
    result = run()
    assert (result.flags, result.findings, result.issues) == ((), (), ())
    assert result.patient_name == "Rekha Bhatt"


# Duplicate bills


def test_bill_used_by_an_earlier_claim() -> None:
    result = run(index=(seen(),))
    assert result.flags == (FraudFlag.DUPLICATE_BILL,)
    assert result.findings[0].evidence["claim_id"] == "OTHER"


def test_only_the_later_claim_is_flagged() -> None:
    assert run(index=(seen(days=1),)).flags == ()


def test_same_moment_flags_exactly_one_of_the_two() -> None:
    assert run(claim_id="A", index=(seen("B", 0),)).flags == ()
    assert run(claim_id="B", index=(seen("A", 0),)).flags == (FraudFlag.DUPLICATE_BILL,)


def test_resending_the_same_claim_is_not_a_duplicate() -> None:
    assert run(index=(seen("NEW"),)).flags == ()


def test_same_bill_scanned_twice_in_one_claim_is_normal() -> None:
    result = run(bills=(bill(), bill()))
    assert (result.flags, result.issues) == ((), ())
    wrong = bill(printed_total=Decimal(1400))
    assert len(run(bills=(wrong, wrong)).findings) == 1


@pytest.mark.parametrize(
    "text", ["sun/2026/91722", " SUN / 2026 / 91722 ", "SUN-2026-91722", "SUN\\2026\\91722"]
)
def test_bill_number_formats_match(text: str) -> None:
    assert normalize_bill_no(text) == "SUN/2026/91722"
    assert run(bills=(bill(bill_no=text),), index=(seen(),)).flags


@pytest.mark.parametrize("missing", [None, "", " / "])
def test_missing_bill_numbers_never_match_each_other(missing: str | None) -> None:
    result = run(bills=(bill(bill_no=missing),), index=(seen(bill_no=""),))
    assert result.flags == ()
    assert "bill_number_missing" in codes(result)


def test_same_stay_and_total_under_another_number_is_only_info() -> None:
    twin = seen(
        bill_no="SUN/2026/1",
        policy_number="STH1",
        admitted=BILL.admitted,
        discharged=BILL.discharged,
        line_total=Decimal(1000),
    )
    result = run(index=(twin,))
    assert (result.flags, result.issues, codes(result)) == ((), (), {"similar_claim"})
    assert not codes(run(index=(twin.model_copy(update={"policy_number": "STH2"}),)))


# Totals


def test_total_mismatch() -> None:
    result = run(bills=(bill(printed_total=Decimal(1400)),))
    assert result.flags == (FraudFlag.TOTAL_MISMATCH,)
    assert "₹1,400" in result.findings[0].message


def test_total_that_may_be_misread_is_not_called_fraud() -> None:
    result = run(bills=(bill(printed_total=Decimal(1400), amounts_agree=False),))
    assert (result.flags, codes(result)) == ((), {"low_confidence_total"})


def test_matching_total_needs_no_second_look() -> None:
    assert not codes(run(bills=(bill(amounts_agree=False),)))


def test_missing_total_goes_to_an_officer() -> None:
    result = run(bills=(bill(printed_total=None),))
    assert (result.flags, codes(result)) == ((), {"printed_total_missing"})


# Names


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Rekha Bhatt", "REKHA  BHATT"),
        ("Mrs. Rekha Bhatt", "Rekha Bhatt"),
        ("Dr Anil Iyer", "Anil lyer"),
        ("Arnav Rao", "Amav Rao"),
        ("Rekha Bhatt", "Bhatt, Rekha"),
        ("R. Bhatt", "Rekha Bhatt"),
        ("Rekha Kumari Bhatt", "Rekha Bhatt"),
    ],
)
def test_same_person(a: str, b: str) -> None:
    assert same_person(a, b)
    assert same_person(b, a)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Rekha Bhatt", "Rekha Rao"),
        ("Ramesh Pillai", "Ramesh Joshi"),
        ("Rekha Bhatt", "Sunita Bhatt"),
        ("Rekha Bhatt", "Rekha Bhat"),
        ("Rekha", "Bhatt"),
    ],
)
def test_different_person(a: str, b: str) -> None:
    assert not same_person(a, b)


def test_other_surname_on_the_discharge_summary() -> None:
    result = run(readings=(BILL, change(DISCHARGE, name="Rekha Rao"), ID_CARD))
    assert result.flags == (FraudFlag.NAME_AGE_MISMATCH,)
    assert result.patient_name == "Rekha Bhatt"
    assert "Rekha Rao" in result.findings[0].message


def test_patient_name_is_the_one_most_documents_share() -> None:
    result = run(readings=(change(BILL, name="Sunita Rao"), DISCHARGE, ID_CARD))
    assert result.patient_name == "Rekha Bhatt"


def test_core_record_is_compared_too() -> None:
    core = Reading(source=Source.CORE, name="Someone Else", birth_year=1975)
    assert run(readings=(BILL, DISCHARGE, ID_CARD, core)).flags == (FraudFlag.NAME_AGE_MISMATCH,)


def test_one_wrong_letter_in_a_doubtful_reading_is_accepted() -> None:
    unsure = change(DISCHARGE, name="Rekha Bhattt", doubtful={"name"})
    assert not codes(run(readings=(BILL, unsure, ID_CARD)))


def test_doubtful_name_that_differs_goes_to_an_officer_without_a_flag() -> None:
    unsure = change(DISCHARGE, name="Rekha Rao", doubtful={"name"})
    result = run(readings=(BILL, unsure, ID_CARD))
    assert (result.flags, codes(result)) == ((), {"low_confidence_name"})


# Ages


@pytest.mark.parametrize(("age", "flagged"), [(49, True), (50, False), (52, False), (53, True)])
def test_ages_may_differ_by_one_year(age: int, flagged: bool) -> None:
    result = run(readings=(BILL, change(DISCHARGE, age=age), ID_CARD))
    assert bool(result.flags) is flagged


@pytest.mark.parametrize(
    ("year", "flagged"), [(1973, True), (1974, False), (1976, False), (1977, True)]
)
def test_age_against_birth_year(year: int, flagged: bool) -> None:
    result = run(readings=(BILL, DISCHARGE, change(ID_CARD, birth_year=year)))
    assert bool(result.flags) is flagged


def test_doubtful_age_goes_to_an_officer_without_a_flag() -> None:
    unsure = change(DISCHARGE, age=81, doubtful={"age"})
    result = run(readings=(BILL, unsure, ID_CARD))
    assert (result.flags, codes(result)) == ((), {"low_confidence_age"})


def test_name_and_age_together_are_one_flag() -> None:
    result = run(readings=(BILL, change(DISCHARGE, name="Rekha Rao", age=37), ID_CARD))
    assert result.flags == (FraudFlag.NAME_AGE_MISMATCH,)
    assert len(result.findings) == 1


# Dates


@pytest.mark.parametrize("which", [0, 1])
def test_discharge_before_admission_on_either_document(which: int) -> None:
    readings = [BILL, DISCHARGE, ID_CARD]
    readings[which] = change(readings[which], discharged=date(2026, 10, 12))
    result = run(readings=tuple(readings))
    assert result.flags == (FraudFlag.IMPOSSIBLE_DATES,)
    assert result.discharged == date(2026, 10, 18)  # admission + 4 room days


def test_same_day_discharge_is_possible() -> None:
    same = {"discharged": BILL.admitted}
    assert run(readings=(change(BILL, **same), change(DISCHARGE, **same))).flags == ()


def test_derived_discharge_needs_room_days() -> None:
    wrong = {"discharged": date(2026, 10, 12)}
    result = run(
        readings=(change(BILL, **wrong), change(DISCHARGE, **wrong)), bills=(bill(room_days=None),)
    )
    assert (result.flags, result.discharged) == ((FraudFlag.IMPOSSIBLE_DATES,), None)


def test_doubtful_dates_go_to_an_officer_without_a_flag() -> None:
    unsure = change(DISCHARGE, discharged=date(2026, 10, 12), doubtful={"discharged"})
    result = run(readings=(BILL, unsure, ID_CARD))
    assert (result.flags, codes(result)) == ((), {"low_confidence_dates"})


def test_different_stays_on_bill_and_summary_go_to_an_officer() -> None:
    result = run(readings=(BILL, change(DISCHARGE, discharged=date(2026, 10, 20)), ID_CARD))
    assert (result.flags, codes(result)) == ((), {"dates_disagree"})


def test_odd_bill_and_lab_dates_are_only_info() -> None:
    result = run(
        bills=(bill(bill_date=date(2026, 10, 1)),),
        lab_dates=(date(2026, 10, 15), date(2026, 11, 30)),
    )
    assert (result.flags, result.issues) == ((), ())
    assert codes(result) == {"bill_before_admission", "lab_outside_stay"}


# Missing data


def test_nothing_readable_does_not_crash_or_accuse() -> None:
    result = run(readings=(), bills=())
    assert (result.flags, result.patient_name, result.admitted) == ((), None, None)


def test_a_doubtful_admission_date_accuses_nobody() -> None:
    """Its year may be misread, which would make any age look wrong."""
    misread = Reading(
        source=Source.BILL, age=52, admitted=date(2046, 11, 21), doubtful=frozenset({"admitted"})
    )
    card = Reading(source=Source.ID_CARD, birth_year=1974)
    base = {
        "claim_id": "A",
        "policy_number": "P",
        "received_at": datetime(2026, 12, 1, tzinfo=UTC),
        "bills": (),
    }
    alone = check(ClaimEvidence.model_validate(base | {"readings": (misread, card)}))
    assert alone.flags == ()
    sure = Reading(source=Source.DISCHARGE, age=52, admitted=date(2026, 11, 21))
    both = check(ClaimEvidence.model_validate(base | {"readings": (misread, sure, card)}))
    assert both.flags == ()
    assert both.admitted == date(2026, 11, 21)
