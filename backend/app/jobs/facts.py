"""What the steps hand to each other through the `runs` table."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from app.domain.models import Condition, Issue, LineItem, Model, Room
from app.extraction.reconcile import Extraction
from app.fraud.models import BillReading, Reading


class Facts(Model):
    """What the documents say, without the evidence, which is in `fields` and `line_items`."""

    lines: tuple[LineItem, ...] = ()
    rooms: tuple[Room, ...] = ()
    readings: tuple[Reading, ...] = ()
    bills: tuple[BillReading, ...] = ()
    lab_dates: tuple[date, ...] = ()
    diagnosis: str | None = None
    condition: Condition = Condition.UNKNOWN
    eyes: int | None = 1
    day_care: bool = False
    hospital: str | None = None
    total_billed: Decimal | None = None
    issues: tuple[Issue, ...] = ()

    @classmethod
    def of(cls, found: Extraction) -> "Facts":
        return cls(
            lines=found.lines,
            rooms=found.rooms,
            readings=found.readings,
            bills=found.bill_readings,
            lab_dates=found.lab_dates,
            diagnosis=found.diagnosis,
            condition=found.condition,
            eyes=found.eyes,
            day_care=found.day_care,
            hospital=found.hospital,
            total_billed=found.total_billed,
            issues=found.issues,
        )


class PolicySource(StrEnum):
    CORE = "core"
    OLD_COPY = "old_copy"
    ID_CARD = "id_card"


class PolicyUsed(Model):
    source: PolicySource
    plan: str | None = None
    member_name: str | None = None
    age: int | None = None
    birth_year: int | None = None
    sum_insured: Decimal | None = None
    first_start: date | None = None
    problem: str | None = None
    """Why the core's record is missing. Set for every source but the core."""


class Problem(Model):
    """Something that went wrong with a file or a service."""

    code: str
    message: str
    needs_officer: bool = True
