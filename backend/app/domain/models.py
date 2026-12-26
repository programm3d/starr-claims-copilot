"""What the rules engine reads and returns. Money is Decimal in, whole rupees out."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Category(StrEnum):
    ROOM_RENT = "room_rent"
    NURSING = "nursing"
    DOCTOR_VISIT = "doctor_visit"
    SURGEON = "surgeon"
    ANAESTHETIST = "anaesthetist"
    OT = "ot"
    PHARMACY = "pharmacy"
    IMPLANTS = "implants"
    CONSUMABLES = "consumables"
    DIAGNOSTICS = "diagnostics"
    NON_PAYABLE = "non_payable"
    UNKNOWN = "unknown"


class Condition(StrEnum):
    CATARACT = "cataract"
    INGUINAL_HERNIA = "inguinal_hernia"
    KNEE_REPLACEMENT = "knee_replacement"
    HYSTERECTOMY = "hysterectomy"
    KIDNEY_STONES = "kidney_stones"
    ACCIDENT = "accident"
    COSMETIC = "cosmetic"
    SELF_INFLICTED = "self_inflicted"
    OTHER_ILLNESS = "other_illness"
    UNKNOWN = "unknown"


class ClaimType(StrEnum):
    INPATIENT = "inpatient"
    DAYCARE = "daycare"


class RoomType(StrEnum):
    NORMAL = "normal"
    ICU = "icu"


class Decision(StrEnum):
    APPROVE = "approve"
    PARTIAL = "partial"
    REJECT = "reject"
    QUERY = "query"


class FraudFlag(StrEnum):
    DUPLICATE_BILL = "duplicate_bill"
    IMPOSSIBLE_DATES = "impossible_dates"
    TOTAL_MISMATCH = "total_mismatch"
    NAME_AGE_MISMATCH = "name_age_mismatch"


class LineItem(Model):
    description: str
    category: Category
    amount: Decimal
    room: int | None = None
    """Index into ClaimFacts.rooms. Needed only when the stay used more than one room."""
    suggested: bool = False
    """The category is the LLM's suggestion, so an officer must check it."""


class Room(Model):
    room_type: RoomType | None
    rate: Decimal | None = None
    days: int | None = None


class ClaimFacts(Model):
    lines: tuple[LineItem, ...]
    rooms: tuple[Room, ...]
    admitted: date | None
    discharged: date | None
    condition: Condition
    says_day_care: bool = False
    """The discharge summary has the words "day care"."""
    network: bool | None = None
    eyes: int | None = 1
    """Eyes treated. None when the documents do not make it clear."""
    outside_india: bool = False


class Policy(Model):
    """From the core. The core wins over the ID card."""

    plan: str
    age: int | None
    sum_insured: Decimal
    first_start: date | None


class Issue(Model):
    """Why an officer has to look. Any issue makes the decision `query`."""

    code: str
    message: str
    clause: str | None = None


class Severity(StrEnum):
    FLAG = "flag"
    """Suspected fraud: returned by the test hook and forces `query`."""
    INFO = "info"
    """Shown to the officer; changes nothing."""


class Finding(Model):
    code: str
    severity: Severity
    message: str
    evidence: dict[str, str] = {}


class TraceRow(Model):
    label: str
    billed: Decimal
    payable: Decimal
    clauses: tuple[str, ...]
    reason: str


class Adjudication(Model):
    ruleset_version: str
    claim_type: ClaimType
    decision: Decision
    reason: str
    """The decision in a sentence or two, starting with the type of claim."""
    billed: Decimal
    payable: int
    clauses: tuple[str, ...]
    lines: tuple[TraceRow, ...]
    """One per bill line, in bill order."""
    adjustments: tuple[TraceRow, ...]
    """Claim-level steps: cataract cap, co-pay, sum insured. Payable is the change, 0 or less."""
    issues: tuple[Issue, ...]
    fraud_flags: tuple[FraudFlag, ...]
