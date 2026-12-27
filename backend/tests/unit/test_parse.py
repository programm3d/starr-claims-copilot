from datetime import date
from decimal import Decimal

import pytest

from app.domain.models import RoomType
from app.extraction import parse


@pytest.mark.parametrize(
    "text",
    [
        "2026-11-07",
        "07/11/2026",
        "7-11-26",
        "7.11.2026",
        "07-Nov-2026",
        "7 November 2026",
        "7th Nov, 2026",
        "2026-11- 07",
        "07/11/2026 10:35 AM",
        "7Nov2026",
    ],
)
def test_dates(text: str) -> None:
    assert parse.day(text) == date(2026, 11, 7)


@pytest.mark.parametrize(
    "text", ["", "2026-13-01", "3026-11-07", "31/02/2026", "Nov 2026", "7 Foo 2026", "12"]
)
def test_not_dates(text: str) -> None:
    assert parse.day(text) is None


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("30,000.00", "30000"),
        ("Rs 1,00,000/-", "100000"),
        ("₹500", "500"),
        ("Rs. 12,500.50", "12500.50"),
        ("400", "400"),
    ],
)
def test_amounts(text: str, value: str) -> None:
    assert parse.amount(text) == Decimal(value)


@pytest.mark.parametrize("text", ["", "abc", "5,30", "1.200.00", "5,300,0", "-500", "3O,000"])
def test_not_amounts(text: str) -> None:
    assert parse.amount(text) is None


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Venkat lyer", "Venkat Iyer"),
        ("GeetaMenon", "Geeta Menon"),
        ("  Geeta   Menon ", "Geeta Menon"),
        ("GEETA MENON", "GEETA MENON"),
        ("Lalitha Pillai", "Lalitha Pillai"),
        ("R2D2", None),
        ("-", None),
    ],
)
def test_names(text: str, value: str | None) -> None:
    assert parse.person(text) == value


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Dengue fever (A90)", "Dengue fever"),
        ("Denguefever(A90)", "Dengue fever"),
        ("Pneumonia ()18.9)", "Pneumonia"),
        ("Fracture of radius (S52.5)", "Fracture of radius"),
        ("Fever S52.5", "Fever"),
        ("Diabetes (type 2)", "Diabetes (type 2)"),
        ("(A90)", None),
    ],
)
def test_diagnosis(text: str, value: str | None) -> None:
    assert parse.diagnosis(text) == value


def test_icd_code() -> None:
    assert parse.icd_code("Dengue fever (A90)") == "A90"
    assert parse.icd_code("Fracture (S52.5)") == "S52.5"
    assert parse.icd_code("Dengue fever") is None


def test_rooms() -> None:
    (room,) = parse.rooms("Single room @ Rs18,000/day x 6") or ()
    assert (room.room_type, room.rate, room.days) == (RoomType.NORMAL, Decimal(18000), 6)
    both = parse.rooms("ICU @ Rs 9,000/day x 2; Twin sharing @ Rs 4,000 per day x 3") or ()
    assert [(r.room_type, r.days) for r in both] == [(RoomType.ICU, 2), (RoomType.NORMAL, 3)]
    (odd,) = parse.rooms("Recliner @ Rs 100/day x 1") or ()
    assert odd.room_type is None
    assert parse.rooms("Single room") is None
    for misread in ("Single room @ Rs 5,0oo/day x 4", "Single room @ Rs 5,OOO/day x 4"):
        (room,) = parse.rooms(misread) or ()
        assert room.rate == 5000


def test_small_ones() -> None:
    assert parse.age("52 / F") == 52
    assert parse.age("1974") is None
    assert parse.policy_number(" sth 2400074") == "STH2400074"
    assert parse.policy_number("STH240007") is None
    assert parse.bill_number("APO/2026/ 17113") == "APO/2026/17113"
    assert parse.item("3. Nursingcharges") == "Nursing charges"


def test_two_digit_birth_years_are_in_the_past() -> None:
    assert parse.birth_day("02/01/57") == date(1957, 1, 2)
    assert parse.birth_day("02/01/2057") == date(2057, 1, 2), "a doubt for later, not a guess"
    assert parse.birth_day("02/01/12") == date(2012, 1, 2)


def test_other_print_styles() -> None:
    assert parse.day("November 7, 2026") == date(2026, 11, 7)
    assert parse.person("Mrs. Esha Rao") == "Esha Rao"
    assert parse.person("Drishti Rao") == "Drishti Rao"
    assert parse.diagnosis("CATARACT") == "Cataract"
    assert parse.diagnosis("cATARaCT") == "Cataract"
    assert parse.diagnosis("Upper Gl endoscopy") == "Upper GI endoscopy"
    assert parse.diagnosis("Kidney Stones") == "Kidney Stones", "a normal way to print it"
    for sign in ("₹ 2 , 7 7 0", "\N{CJK UNIFIED IDEOGRAPH-5929} 2 , 7 7 0"):
        assert parse.amount(sign) == 2770


def test_absurd_numbers_are_not_values() -> None:
    assert parse.amount("99,999,999.99") == Decimal("99999999.99")
    assert parse.amount("100000000") is None
    assert parse.amount("9" * 25) is None
    assert parse.rooms("Single room @ Rs 5,000/day x 99999") is None
