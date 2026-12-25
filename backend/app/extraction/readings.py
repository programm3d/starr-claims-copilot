"""What one reader (OCR or the LLM) saw on one page: text exactly as printed, not yet parsed."""

from pydantic import Field

from app.db.models import DocType
from app.domain.models import Model
from app.extraction.ocr import Box

FIELDS = (
    "name",
    "age",
    "birth_date",
    "policy_number",
    "admitted",
    "discharged",
    "diagnosis",
    "procedure",
    "history",
    "bill_no",
    "bill_date",
    "room",
    "printed_total",
    "plan",
    "sum_insured",
    "collected",
)
"""The same names on every page type. Structured output allows at most 16 that may be null."""


class Found(Model):
    text: str
    box: Box | None = None
    confidence: float = 1.0


class RawLine(Model):
    """One row of the bill's table. Either part can be empty if it was not found."""

    description: Found
    amount: Found


class PageReading(Model):
    page_id: str
    doc_type: DocType | None = None
    fields: dict[str, Found] = Field(default_factory=dict)
    lines: tuple[RawLine, ...] = ()
    room_rate: Found | None = None
    room_days: Found | None = None
    """Printed apart from the room, and not yet checked against the rent."""
    adjustments: tuple[Found, ...] = ()
    """Amounts, unless zero, in rows about discounts, taxes, advances and dues."""
