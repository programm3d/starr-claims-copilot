"""Tables. Everything read from documents belongs to a run: the same claim can be sent again
with other files, and the older results must stay explainable."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Numeric,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import Text

from app.domain.models import Category, Decision, Severity


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {  # noqa: RUF012
        str: Text,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        list[str]: ARRAY(Text),
        Decimal: Numeric(12, 2),
    }


def choice(values: type[StrEnum], name: str) -> Enum:
    """Text with a CHECK constraint: easier to extend than a Postgres enum type."""
    return Enum(
        values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=40,
        values_callable=lambda e: [member.value for member in e],
    )


class ClaimSource(StrEnum):
    UPLOAD = "upload"
    EVAL = "eval"
    SEED = "seed"


class RunStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class NetworkSource(StrEnum):
    """Who said whether the hospital is in the network."""

    REQUEST = "request"
    HOSPITAL = "hospital"
    OFFICER = "officer"


class ClaimStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    DECIDED = "decided"


class DocType(StrEnum):
    BILL = "bill"
    DISCHARGE = "discharge"
    PRESCRIPTION = "prescription"
    ID = "id"
    LAB = "lab"
    OTHER = "other"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Role(StrEnum):
    OFFICER = "officer"
    ADMIN = "admin"


class OfficerAction(StrEnum):
    APPROVE = "approve"
    """Accept the recommendation, whatever it is."""
    OVERRIDE = "override"


class SubmissionState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SUBMITTED = "submitted"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    MISMATCH = "mismatch"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


def uuid_key() -> Mapped[UUID]:
    return mapped_column(primary_key=True, default=uuid4)


def number_key() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(always=True), primary_key=True)


def created() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


def run_ref() -> Mapped[UUID]:
    return mapped_column(ForeignKey("runs.id"), index=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = uuid_key()
    username: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str]
    role: Mapped[Role] = mapped_column(choice(Role, "role"))
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = created()


class Claim(Base):
    __tablename__ = "claims"
    __table_args__ = (Index(None, "status", "received_at"),)

    id: Mapped[UUID] = uuid_key()
    external_id: Mapped[str] = mapped_column(unique=True)
    policy_number: Mapped[str]
    claim_type: Mapped[str] = mapped_column(server_default="inpatient")
    """As in the newest recommendation. The rules decide it."""
    source: Mapped[ClaimSource] = mapped_column(choice(ClaimSource, "source"))
    network: Mapped[bool | None]
    network_source: Mapped[NetworkSource | None] = mapped_column(
        choice(NetworkSource, "network_source")
    )
    status: Mapped[ClaimStatus] = mapped_column(
        choice(ClaimStatus, "status"), server_default=ClaimStatus.QUEUED.value
    )
    received_at: Mapped[datetime] = created()
    """First arrival. A resend keeps it, so a duplicate bill is always the later claim."""
    ready_at: Mapped[datetime | None]
    decided_at: Mapped[datetime | None]
    assigned_to: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(server_default="1")
    """Raised by every decision, new run and new recommendation; a stale version is refused."""


class Hospital(Base):
    """What officers have said about a hospital, for later claims from it."""

    __tablename__ = "hospitals"

    key: Mapped[str] = mapped_column(primary_key=True)
    """Name and place as printed on its bills, without spaces and signs."""
    name: Mapped[str]
    network: Mapped[bool]
    set_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    set_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Run(Base):
    """One pass through the pipeline. The highest number is the current one."""

    __tablename__ = "runs"
    __table_args__ = (UniqueConstraint("claim_id", "number"),)

    id: Mapped[UUID] = uuid_key()
    claim_id: Mapped[UUID] = mapped_column(ForeignKey("claims.id"))
    number: Mapped[int]
    request_hash: Mapped[str]
    """Same claim and same hash means the same request sent twice."""
    file_urls: Mapped[list[str]] = mapped_column(server_default="{}")
    status: Mapped[RunStatus] = mapped_column(
        choice(RunStatus, "status"), server_default=RunStatus.QUEUED.value
    )
    step: Mapped[str | None]
    error: Mapped[str | None]
    problems: Mapped[list[Any]] = mapped_column(server_default="[]")
    """What went wrong on the way, such as a file that could not be downloaded."""
    facts: Mapped[dict[str, Any] | None]
    """What the documents say, as input for the fraud checks and the rules."""
    policy: Mapped[dict[str, Any] | None]
    """The policy as used for this run, and where it came from."""
    created_at: Mapped[datetime] = created()
    ready_at: Mapped[datetime | None]


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("run_id", "position"),)

    id: Mapped[UUID] = uuid_key()
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int]
    sha256: Mapped[str] = mapped_column(index=True)
    storage_key: Mapped[str]
    original_name: Mapped[str]
    mime: Mapped[str]


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("document_id", "page_no"),)

    id: Mapped[UUID] = uuid_key()
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id"))
    page_no: Mapped[int]
    doc_type: Mapped[DocType | None] = mapped_column(choice(DocType, "doc_type"))
    width: Mapped[int]
    height: Mapped[int]
    image_key: Mapped[str]
    ocr_words: Mapped[list[Any] | None]
    """Text, box, confidence and line number of each word."""
    quarter_turns: Mapped[int] = mapped_column(server_default="0")
    tilt: Mapped[float] = mapped_column(server_default="0")


class ExtractedField(Base):
    """One reading of one field. Where documents differ there are several, one of them chosen."""

    __tablename__ = "fields"
    __table_args__ = (
        Index("uq_fields_chosen", "run_id", "name", unique=True, postgresql_where=text("chosen")),
    )

    id: Mapped[int] = number_key()
    run_id: Mapped[UUID] = run_ref()
    name: Mapped[str]
    value: Mapped[str | None]
    raw_text: Mapped[str | None]
    page_id: Mapped[UUID | None] = mapped_column(ForeignKey("pages.id"))
    bbox: Mapped[list[Any] | None]
    confidence: Mapped[Confidence] = mapped_column(choice(Confidence, "confidence"))
    method: Mapped[str]
    chosen: Mapped[bool]


class BillLine(Base):
    __tablename__ = "line_items"
    __table_args__ = (UniqueConstraint("run_id", "position"),)

    id: Mapped[int] = number_key()
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int]
    page_id: Mapped[UUID | None] = mapped_column(ForeignKey("pages.id"))
    bbox: Mapped[list[Any] | None]
    description: Mapped[str]
    category: Mapped[Category] = mapped_column(choice(Category, "category"))
    amount: Mapped[Decimal]
    confidence: Mapped[Confidence] = mapped_column(choice(Confidence, "confidence"))


class PolicyRecord(Base):
    """Copy of the core's record. `plan` is our plan name, not the core's code."""

    __tablename__ = "policies"

    policy_number: Mapped[str] = mapped_column(primary_key=True)
    plan: Mapped[str]
    member_name: Mapped[str]
    age: Mapped[int]
    date_of_birth: Mapped[date]
    sum_insured: Mapped[Decimal]
    first_start_date: Mapped[date]
    fetched_at: Mapped[datetime] = created()


class FindingRow(Base):
    __tablename__ = "findings"

    id: Mapped[int] = number_key()
    run_id: Mapped[UUID] = run_ref()
    code: Mapped[str]
    severity: Mapped[Severity] = mapped_column(choice(Severity, "severity"))
    message: Mapped[str]
    evidence: Mapped[dict[str, Any]] = mapped_column(server_default="{}")


class AdjudicationRow(Base):
    """What the copilot recommends. Never edited; what officers change is in their decision."""

    __tablename__ = "adjudications"

    id: Mapped[int] = number_key()
    run_id: Mapped[UUID] = run_ref()
    ruleset_version: Mapped[str]
    decision: Mapped[Decision] = mapped_column(choice(Decision, "decision"))
    billed: Mapped[Decimal]
    payable: Mapped[int] = mapped_column(BigInteger)
    clauses: Mapped[list[str]]
    trace: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = created()


class ExplanationRow(Base):
    """A recommendation in plain words, written by the LLM and checked. Shown, never used."""

    __tablename__ = "explanations"

    id: Mapped[int] = number_key()
    adjudication_id: Mapped[int] = mapped_column(ForeignKey("adjudications.id"), unique=True)
    summary: Mapped[str | None]
    clauses: Mapped[dict[str, Any]]
    """For each clause number, what it means here and a quote from the policy."""
    created_at: Mapped[datetime] = created()


class OfficerDecision(Base):
    __tablename__ = "decisions"
    __table_args__ = (UniqueConstraint("claim_id", "version"),)

    id: Mapped[UUID] = uuid_key()
    claim_id: Mapped[UUID] = mapped_column(ForeignKey("claims.id"))
    version: Mapped[int]
    adjudication_id: Mapped[int] = mapped_column(ForeignKey("adjudications.id"))
    officer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[OfficerAction] = mapped_column(choice(OfficerAction, "action"))
    decision: Mapped[Decision] = mapped_column(choice(Decision, "decision"))
    payable: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str | None]
    line_changes: Mapped[list[Any]] = mapped_column(server_default="[]")
    """Bill lines the officer changed: line, label, billed, before and after."""
    created_at: Mapped[datetime] = created()


class CoreSubmission(Base):
    __tablename__ = "core_submissions"

    id: Mapped[UUID] = uuid_key()
    decision_id: Mapped[UUID] = mapped_column(ForeignKey("decisions.id"), unique=True)
    request_id: Mapped[UUID] = mapped_column(unique=True)
    state: Mapped[SubmissionState] = mapped_column(
        choice(SubmissionState, "state"), server_default=SubmissionState.PENDING.value
    )
    attempts: Mapped[int] = mapped_column(server_default="0")
    reference_number: Mapped[str | None]
    last_error: Mapped[str | None]
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class BillIndexRow(Base):
    __tablename__ = "bill_index"
    __table_args__ = (UniqueConstraint("bill_no", "claim_id"),)

    id: Mapped[int] = number_key()
    bill_no: Mapped[str]
    """From app.fraud.signals.normalize_bill_no."""
    claim_id: Mapped[UUID] = mapped_column(ForeignKey("claims.id"), index=True)
    policy_number: Mapped[str] = mapped_column(index=True)
    admitted: Mapped[date | None]
    discharged: Mapped[date | None]
    line_total: Mapped[Decimal | None]
    received_at: Mapped[datetime]


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_waiting", "run_after", "id", postgresql_where=text("state = 'queued'")),
        Index("ix_jobs_leased", "locked_until", postgresql_where=text("state = 'running'")),
        CheckConstraint(
            "(state = 'running') = (lease IS NOT NULL AND locked_until IS NOT NULL)",
            name="lease_while_running",
        ),
    )

    id: Mapped[int] = number_key()
    claim_id: Mapped[UUID | None] = mapped_column(ForeignKey("claims.id"), index=True)
    run_id: Mapped[UUID | None] = mapped_column(ForeignKey("runs.id"), index=True)
    step: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    dedupe_key: Mapped[str | None] = mapped_column(unique=True)
    state: Mapped[JobState] = mapped_column(
        choice(JobState, "state"), server_default=JobState.QUEUED.value
    )
    attempts: Mapped[int] = mapped_column(server_default="0")
    max_attempts: Mapped[int] = mapped_column(server_default="5")
    run_after: Mapped[datetime] = created()
    lease: Mapped[UUID | None]
    """Changes on every attempt, so a worker that lost its job cannot finish it."""
    locked_until: Mapped[datetime | None]
    last_error: Mapped[str | None]
    duration_ms: Mapped[int | None]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4), server_default="0")
    created_at: Mapped[datetime] = created()
    finished_at: Mapped[datetime | None]


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(primary_key=True)
    last_seen: Mapped[datetime]


class AuditEvent(Base):
    """Append-only: database triggers refuse UPDATE, DELETE and TRUNCATE."""

    __tablename__ = "audit_events"
    __table_args__ = (Index(None, "claim_id", "id"),)

    id: Mapped[int] = number_key()
    at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    actor: Mapped[str]
    """`system`, or `user:<id>`."""
    claim_id: Mapped[UUID | None] = mapped_column(ForeignKey("claims.id"))
    action: Mapped[str]
    before: Mapped[dict[str, Any] | None]
    after: Mapped[dict[str, Any] | None]
    ruleset_version: Mapped[str | None]
    model_id: Mapped[str | None]
    prompt_version: Mapped[str | None]
