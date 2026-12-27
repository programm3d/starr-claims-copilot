"""Printed text to values. Each function returns None when the text is not clearly one value."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal

from app.domain.models import Room, RoomType
from app.rules.catalog import known_spelling

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
AMOUNT = r"(?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d{1,2})?"

DATE = (
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"
    r"|\d{1,2}(?:st|nd|rd|th)?[-/ ]?[a-z]{3,9}\.?[-/, ]*\d{2,4}"
    r"|[a-z]{3,9}\.? ?\d{1,2}(?:st|nd|rd|th)?, ?\d{4})"
)
TITLE = r"(?:mr|mrs|ms|miss|master|mast|baby|smt|shri|sri|kum|dr)"


def close_up(text: str) -> str:
    """`2 , 7 7 0` to `2,770`: digits that OCR spaced out."""
    return re.sub(r"(?<=[\d,.]) (?=[\d,.])", "", text)


def squash(text: str) -> str:
    """For comparing: OCR often drops or adds spaces."""
    return re.sub(r"[\W_]+", "", text).casefold()


MAX_AMOUNT = Decimal(10) ** 8
"""10 crore. Anything above is a misreading, such as two numbers read as one."""


def amount(text: str) -> Decimal | None:
    # One sign or foreign letter in front is a rupee sign that OCR did not know.
    cleaned = re.sub(r"(?i)\s|rs\.?|inr|/-", "", text)
    cleaned = re.sub(r"^(?:[^\w.,()-]|[^\W\d_a-zA-Z])", "", cleaned)
    if not re.fullmatch(AMOUNT, cleaned):
        return None
    value = Decimal(cleaned.replace(",", ""))
    return value if value < MAX_AMOUNT else None


def leading_amount(text: str) -> Decimal | None:
    """`4,800.00 LOS (days) :7`: the next label was not known, so its text came along."""
    m = re.match(rf"(?i)(?:rs\.?|inr|₹)?\s*({AMOUNT})(?=[\s/]|$)", text.strip())
    return amount(text) or (amount(m[1]) if m else None)


def day(text: str) -> date | None:
    """ISO, or day first: 27/11/2026, 27-Nov-2026, 27 November 26."""
    text = re.sub(r"\s*([-/.,])\s*", r"\1", text.strip().lower())
    text = re.sub(r"[ t,]+\d{1,2}:\d\d.*$", "", text)
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text):
        year, month, dom = map(int, m.groups())
    elif m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d\d)", text):
        dom, month, year = map(int, m.groups())
    elif m := re.fullmatch(
        r"(\d{1,2})(?:st|nd|rd|th)?[-/., ]?([a-z]{3})[a-z]*[-/., ]*(\d{4}|\d\d)", text
    ):
        if m[2] not in MONTHS:
            return None
        dom, month, year = int(m[1]), MONTHS.index(m[2]) + 1, int(m[3])
    elif m := re.fullmatch(r"([a-z]{3})[a-z]*\.? ?(\d{1,2})(?:st|nd|rd|th)?,(\d{4})", text):
        if m[1] not in MONTHS:
            return None
        dom, month, year = int(m[2]), MONTHS.index(m[1]) + 1, int(m[3])
    else:
        return None
    year += 2000 if year < 100 else 0
    if not 1900 <= year < 2100:
        return None
    try:
        return date(year, month, dom)
    except ValueError:
        return None


def birth_day(text: str) -> date | None:
    """`02/01/57` is 1957: nobody is born in the future."""
    born = day(text)
    if born and born > datetime.now(UTC).date() and not re.search(r"\d{4}", text):
        return born.replace(year=born.year - 100, day=min(born.day, 28))
    return born


def person(text: str) -> str | None:
    text = " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).split()).strip(" .,:;-|")
    text = re.sub(rf"(?i)^{TITLE}\b[. ]*(?=\w)", "", text)
    # In this print, capital I and small l look the same, and no name starts with a small l.
    text = re.sub(r"\bl(?=[a-z])", "I", text)
    return text if len(squash(text)) >= 2 and not re.search(r"\d", text) else None


def age(text: str) -> int | None:
    m = re.match(r"\s*(\d{1,3})(?!\d)", text)
    return int(m[1]) if m and int(m[1]) <= 120 else None


def policy_number(text: str) -> str | None:
    cleaned = re.sub(r"[\W_]", "", text).upper()
    return cleaned if re.fullmatch(r"STH\d{7}", cleaned) else None


def bill_number(text: str) -> str | None:
    cleaned = re.sub(r"\s", "", text).strip(".:")
    return cleaned if re.search(r"\d", cleaned) else None


def diagnosis(text: str) -> str | None:
    """Without the ICD code, which `icd_code` returns."""
    text = re.sub(r"\s*(?:\(\S*\d.*|\b[A-Z]\d\d(?:\.\w{1,4})?)$", "", " ".join(text.split()))
    text = text.strip(" .,:;-(")
    return known_spelling(text) or text or None


def icd_code(text: str) -> str | None:
    m = re.search(r"\b([A-Z]\d\d(?:\.[0-9A-Z]{1,4})?)\)?\s*$", text)
    return m[1] if m else None


def item(text: str) -> str | None:
    text = " ".join(re.sub(r"^\s*\d{1,2}[.)]\s*", "", text).split()).strip(" .,:;-|")
    return known_spelling(text) or text or None


def phrase(text: str) -> str | None:
    return " ".join(text.split()) or None


def rooms(text: str) -> tuple[Room, ...] | None:
    """`Single room @ Rs 5,000/day x 6`. More than one when the stay used several rooms."""
    found = []
    pattern = (
        rf"([a-z][a-z \-]*?)\s*@\s*(?:rs\.?|₹|inr)?\s*({AMOUNT})\s*/?\s*(?:per\s*)?day"
        r"\s*[x*\N{MULTIPLICATION SIGN}]\s*(\d{1,3})(?!\d)"
    )
    for kind, rate, days in re.findall(pattern, _zeros(text.lower())):
        found.append(Room(room_type=room_type(kind), rate=amount(rate), days=int(days)))
    return tuple(found) or None


def _zeros(text: str) -> str:
    """`5,0oo` is 5,000."""
    return re.sub(r"(?<=[\d,])o+(?=[,./ ]|$)", lambda m: "0" * len(m[0]), text)


def room_type(text: str) -> RoomType | None:
    if re.search(r"(?i)icu|intensive", text):
        return RoomType.ICU
    known = re.search(r"(?i)room|ward|single|private|shar|deluxe|suite|general", text)
    return RoomType.NORMAL if known else None


def days(text: str) -> int | None:
    m = re.fullmatch(r"(\d{1,3})(?: ?days?)?", text.strip(), re.IGNORECASE)
    return int(m[1]) if m else None
