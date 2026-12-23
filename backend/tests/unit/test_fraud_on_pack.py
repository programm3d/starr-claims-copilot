"""Exactly the seven suspicious pack claims are flagged, whatever the order of arrival."""

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.models import FraudFlag
from app.fraud.models import BillReading, ClaimEvidence, FraudResult, IndexedBill, Reading, Source
from app.fraud.signals import check

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
CLAIMS: dict[str, Any] = json.loads((FIXTURES / "transcribed_claims.json").read_text("utf-8"))
CORE: dict[str, Any] = json.loads((FIXTURES / "core_policies.json").read_text("utf-8"))

EXPECTED = {
    "CLM008": (FraudFlag.TOTAL_MISMATCH,),
    "CLM016": (FraudFlag.IMPOSSIBLE_DATES,),
    "CLM023": (FraudFlag.NAME_AGE_MISMATCH,),
    "CLM032": (FraudFlag.DUPLICATE_BILL,),
    "CLM041": (FraudFlag.TOTAL_MISMATCH,),
    "CLM049": (FraudFlag.NAME_AGE_MISMATCH,),
    "CLM056": (FraudFlag.DUPLICATE_BILL,),
}


def evidence(claim_id: str, received_at: datetime, index: tuple[IndexedBill, ...]) -> ClaimEvidence:
    claim = CLAIMS[claim_id]
    b, s, card = claim["bill"], claim["discharge"], claim["id_card"]
    core = CORE[claim["policy_number"]]

    def stay(source: Source, doc: dict[str, Any]) -> Reading:
        return Reading(
            source=source,
            name=doc["patient"],
            age=doc["age"],
            admitted=date.fromisoformat(doc["admitted"]),
            discharged=date.fromisoformat(doc["discharged"]),
        )

    return ClaimEvidence(
        claim_id=claim_id,
        policy_number=claim["policy_number"],
        received_at=received_at,
        readings=(
            stay(Source.BILL, b),
            stay(Source.DISCHARGE, s),
            Reading(source=Source.ID_CARD, name=card["member"], birth_year=int(card["dob"][:4])),
            Reading(
                source=Source.CORE,
                name=core["MemberName"],
                age=int(core["Age"]),
                birth_year=int(core["DateOfBirth"][:4]),
            ),
        ),
        bills=(
            BillReading(
                bill_no=b["bill_no"],
                line_total=Decimal(sum(row["amount"] for row in b["lines"])),
                printed_total=Decimal(b["printed_total"]),
                bill_date=date.fromisoformat(b["bill_date"]),
                room_days=b["room_days"],
            ),
        ),
        index=index,
    )


def process(order: Iterable[str]) -> dict[str, FraudResult]:
    index: list[IndexedBill] = []
    results = {}
    for minute, claim_id in enumerate(order):
        now = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=minute)
        ev = evidence(claim_id, now, tuple(index))
        results[claim_id] = check(ev)
        index.append(
            IndexedBill(
                claim_id=claim_id,
                bill_no=ev.bills[0].bill_no or "",
                received_at=now,
                policy_number=ev.policy_number,
                admitted=ev.readings[0].admitted,
                discharged=ev.readings[0].discharged,
                line_total=ev.bills[0].line_total,
            )
        )
    return results


def flagged(results: dict[str, FraudResult]) -> dict[str, tuple[FraudFlag, ...]]:
    return {claim_id: r.flags for claim_id, r in results.items() if r.flags}


def test_exactly_the_seven_claims_and_no_doubts_on_the_rest() -> None:
    results = process(CLAIMS)
    assert flagged(results) == EXPECTED
    assert {k: r.issues for k, r in results.items() if r.issues} == {}


def test_the_flag_follows_whichever_claim_arrived_second() -> None:
    found = flagged(process(reversed(list(CLAIMS))))
    duplicates = {k for k, flags in found.items() if FraudFlag.DUPLICATE_BILL in flags}
    assert duplicates == {"CLM004", "CLM021"}
    assert found.keys() - duplicates == EXPECTED.keys() - {"CLM032", "CLM056"}


def test_resending_clm004_is_not_flagged() -> None:
    first = datetime(2026, 12, 1, tzinfo=UTC)
    number = CLAIMS["CLM004"]["bill"]["bill_no"]
    index = (
        IndexedBill(claim_id="CLM004", bill_no=number, received_at=first),
        IndexedBill(claim_id="CLM032", bill_no=number, received_at=first + timedelta(hours=1)),
    )
    assert check(evidence("CLM004", first, index)).flags == ()


def test_impossible_dates_give_the_gold_discharge_date() -> None:
    assert process(["CLM016"])["CLM016"].discharged == date(2026, 10, 17)


def test_names_and_dates_match_the_bill_everywhere_else() -> None:
    for claim_id, result in process(CLAIMS).items():
        claim = CLAIMS[claim_id]["bill"]
        assert result.patient_name == claim["patient"]
        if claim_id != "CLM016":
            assert str(result.discharged) == claim["discharged"]
