"""Printed text to values. Each function returns None when the text is not clearly one value."""

import re
from datetime import date
from decimal import Decimal

from app.domain.models import Room, RoomType
from app.rules.catalog import known_spelling

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
AMOUNT = r"(?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d{1,2})?"


def squash(text: str) -> str:
    """For comparing: OCR often drops or adds spaces."""
    return re.sub(r"[\W_]+", "", text).casefold()


def amount(text: str) -> Decimal | None:
    cleaned = re.sub(r"(?i)\s|₹|rs\.?|inr|/-", "", text)
    return Decimal(cleaned.replace(",", "")) if re.fullmatch(AMOUNT, cleaned) else None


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
    else:
        return None
    year += 2000 if year < 100 else 0
    if not 1900 <= year < 2100:
        return None
    try:
        return date(year, month, dom)
    except ValueError:
        return None


def person(text: str) -> str | None:
    text = " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).split()).strip(" .,:;-|")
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
        r"\s*[x*\N{MULTIPLICATION SIGN}]\s*(\d+)"
    )
    for kind, rate, days in re.findall(pattern, text.lower()):
        intensive = re.search(r"icu|intensive", kind)
        known = intensive or re.search(r"room|ward|single|private|shar|deluxe|suite|general", kind)
        room_type = RoomType.ICU if intensive else RoomType.NORMAL if known else None
        found.append(Room(room_type=room_type, rate=amount(rate), days=int(days)))
    return tuple(found) or None
