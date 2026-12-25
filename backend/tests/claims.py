"""The pack's claims for tests: saved OCR words, a scripted LLM reader, and the whole decision."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from app.db.models import DocType
from app.domain.models import Adjudication, ClaimFacts, Policy
from app.extraction import labels
from app.extraction.classify import classify
from app.extraction.readings import Found, PageReading, RawLine
from app.extraction.reconcile import Extraction, reconcile
from app.fraud.models import ClaimEvidence, FraudResult, IndexedBill, Reading, Source
from app.fraud.signals import check
from app.rules.engine import adjudicate
from app.rules.ruleset import ruleset_for
from tools.save_ocr import load

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
CLAIMS: dict[str, Any] = json.loads((FIXTURES / "transcribed_claims.json").read_text("utf-8"))
CORE: dict[str, Any] = json.loads((FIXTURES / "core_policies.json").read_text("utf-8"))
SAVED = load()


@cache
def ocr_readings(claim_id: str) -> tuple[PageReading, ...]:
    pages = []
    for name in CLAIMS[claim_id]["doc_types"]:
        text = SAVED[f"{claim_id}/{name}"]
        pages.append(labels.read(name, text, classify(text.text)))
    return tuple(pages)


def llm_readings(claim_id: str) -> dict[str, PageReading]:
    """What a perfect reader would copy, built from the checked transcription."""
    claim = CLAIMS[claim_id]
    bill, stay, card = claim["bill"], claim["discharge"], claim["id_card"]
    patient = {"name": bill["patient"]}
    kind = "ICU" if bill["room_type"].lower() == "icu" else "Single room"
    printed: dict[str, dict[str, Any]] = {
        "bill": patient
        | {k: bill[k] for k in ("bill_no", "bill_date", "admitted", "discharged")}
        | {
            "age": f"{bill['age']} / F",
            "policy_number": claim["policy_number"],
            "printed_total": f"{bill['printed_total']:,}.00",
            "room": f"{kind} @ Rs {bill['room_rate']:,}/day x {bill['room_days']}",
        },
        "discharge": {
            "name": stay["patient"],
            "age": f"{stay['age']} years",
            "admitted": stay["admitted"],
            "discharged": stay["discharged"],
            "diagnosis": f"{stay['diagnosis']} (A00)",
        },
        "id": {
            "name": card["member"],
            "policy_number": claim["policy_number"],
            "birth_date": card["dob"],
            "plan": card["plan"],
            "sum_insured": f"Rs {card['sum_insured']:,}",
        },
        "rx": patient,
        "lab": patient,
    }
    readings = {}
    for name, kind in claim["doc_types"].items():
        rows = bill["lines"] if kind == "bill" else ()
        readings[name] = PageReading(
            page_id=name,
            doc_type=DocType("prescription" if kind == "rx" else kind),
            fields={k: Found(text=str(v)) for k, v in printed[kind].items()},
            lines=tuple(line(row["item"], f"{row['amount']:,}.00") for row in rows),
        )
    return readings


def line(description: str, amount: str) -> RawLine:
    return RawLine(description=Found(text=description), amount=Found(text=amount))


def page_of(claim_id: str, kind: str) -> str:
    types: dict[str, str] = CLAIMS[claim_id]["doc_types"]
    return next(name for name, k in types.items() if k == kind)


def extracted(
    claim_id: str,
    ocr: tuple[PageReading, ...] | None = None,
    llm: dict[str, PageReading] | None = None,
    look_again: Callable[[str], PageReading] | None = None,
) -> Extraction:
    """Without `look_again`, a second look sees what OCR truly sees on that page."""
    honest = {page.page_id: page for page in ocr_readings(claim_id)}
    return reconcile(
        CLAIMS[claim_id]["policy_number"],
        ocr or ocr_readings(claim_id),
        llm or {},
        look_again or honest.__getitem__,
    )


def received(claim_id: str) -> datetime:
    """In the order of their numbers."""
    return datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=int(claim_id[3:]))


def decide(
    claim_id: str, found: Extraction, index: tuple[IndexedBill, ...] = ()
) -> tuple[FraudResult, Adjudication]:
    policy_number = CLAIMS[claim_id]["policy_number"]
    core = CORE[policy_number]
    born = date.fromisoformat(core["DateOfBirth"])
    member = Reading(
        source=Source.CORE, name=core["MemberName"], age=int(core["Age"]), birth_year=born.year
    )
    fraud = check(
        ClaimEvidence(
            claim_id=claim_id,
            policy_number=policy_number,
            received_at=received(claim_id),
            readings=(*found.readings, member),
            bills=found.bill_readings,
            index=index,
            lab_dates=found.lab_dates,
        )
    )
    assert fraud.admitted
    ruleset = ruleset_for(fraud.admitted)
    plan = ruleset.plan_for_core_code(core["Plan"])
    result = adjudicate(
        ClaimFacts(
            lines=found.lines,
            rooms=found.rooms,
            admitted=fraud.admitted,
            discharged=fraud.discharged,
            condition=found.condition,
            eyes=found.eyes,
            says_day_care=found.day_care,
        ),
        Policy(
            plan=plan,
            age=int(core["Age"]),
            sum_insured=Decimal(core["SumInsured"]),
            first_start=date.fromisoformat(core["FirstPolicyStartDate"]),
        ),
        ruleset,
        fraud_flags=fraud.flags,
        issues=(*fraud.issues, *found.issues),
    )
    return fraud, result
