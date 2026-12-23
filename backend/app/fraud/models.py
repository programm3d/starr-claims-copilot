"""What the fraud checks read and return."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from app.domain.models import Finding, FraudFlag, Issue, Model


class Source(StrEnum):
    BILL = "bill"
    DISCHARGE = "discharge summary"
    ID_CARD = "ID card"
    CORE = "core record"


class Reading(Model):
    """What one document says about the patient and the stay. None means not found.

    Leave handwritten prescriptions out: their names are too unreliable to compare.
    """

    source: Source
    name: str | None = None
    age: int | None = None
    birth_year: int | None = None
    admitted: date | None = None
    discharged: date | None = None
    doubtful: frozenset[str] = frozenset()
    """Fields where OCR and the LLM disagree, or confidence is low."""


class BillReading(Model):
    """One bill. Repeated copies inside a claim are merged before this point or here."""

    bill_no: str | None
    line_total: Decimal
    printed_total: Decimal | None
    amounts_agree: bool = True
    """OCR and the LLM read the same lines and the same total."""
    bill_date: date | None = None
    room_days: int | None = None


class IndexedBill(Model):
    """A bill already seen, from the bill index."""

    claim_id: str
    bill_no: str
    received_at: datetime
    policy_number: str | None = None
    admitted: date | None = None
    discharged: date | None = None
    line_total: Decimal | None = None


class ClaimEvidence(Model):
    claim_id: str
    policy_number: str
    received_at: datetime
    """First time this claim arrived. A resend keeps it."""
    readings: tuple[Reading, ...]
    bills: tuple[BillReading, ...]
    index: tuple[IndexedBill, ...] = ()
    lab_dates: tuple[date, ...] = ()


class FraudResult(Model):
    flags: tuple[FraudFlag, ...]
    findings: tuple[Finding, ...]
    issues: tuple[Issue, ...]
    """Doubts that need an officer but are not signs of fraud."""
    patient_name: str | None
    admitted: date | None
    discharged: date | None
    """Admission + room days when the printed discharge date is impossible."""
