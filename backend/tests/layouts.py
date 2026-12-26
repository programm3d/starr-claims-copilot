"""Scores the reader on claims in layouts the pack does not have."""

import gzip
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.domain.models import Adjudication, ClaimFacts, ClaimType, Decision, FraudFlag, Policy
from app.extraction import labels
from app.extraction.classify import classify
from app.extraction.ocr import Box, PageText, Word
from app.extraction.parse import squash
from app.extraction.readings import PageReading
from app.extraction.reconcile import Extraction, reconcile
from app.fraud.models import ClaimEvidence, FraudResult, IndexedBill, Reading, Source
from app.fraud.signals import check
from app.rules.engine import adjudicate
from app.rules.ruleset import ruleset_for
from tests.claims import FIXTURES

START = datetime(2026, 12, 1, tzinfo=UTC)
ALTERED = {
    "": (),
    "total": (FraudFlag.TOTAL_MISMATCH,),
    "dates": (FraudFlag.IMPOSSIBLE_DATES,),
}


def load(which: str) -> dict[str, Any]:
    path = FIXTURES / f"new_layouts_{which}.json.gz"
    saved: dict[str, Any] = json.loads(gzip.decompress(path.read_bytes()))
    return saved


def page_text(page: dict[str, Any]) -> PageText:
    words = tuple(Word(t, Box(*box), c, n) for t, box, c, n in page["words"])
    return PageText(words, page["quarter_turns"], page["tilt"])


def read(claim: dict[str, Any], llm: dict[str, PageReading]) -> Extraction:
    pages: list[PageReading] = []
    for name, page in claim["pages"].items():
        text = page_text(page)
        pages.append(labels.read(name, text, classify(text.text)))
    again = {p.page_id: p for p in pages}
    return reconcile(claim["truth"]["policy_number"], pages, llm, again.__getitem__)


def decide(
    claim: dict[str, Any],
    llm: dict[str, PageReading] | None = None,
    name: str = "X",
    earlier: Sequence[IndexedBill] = (),
    received_at: datetime = START,
) -> tuple[Extraction, FraudResult, Adjudication]:
    """OCR only, unless the LLM's readings are given."""
    truth, found = claim["truth"], read(claim, llm or {})
    born = date.fromisoformat(truth["dob"])
    core = Reading(source=Source.CORE, name=truth["name"], age=truth["age"], birth_year=born.year)
    fraud = check(
        ClaimEvidence(
            claim_id=name,
            policy_number=truth["policy_number"],
            received_at=received_at,
            readings=(*found.readings, core),
            bills=found.bill_readings,
            index=tuple(earlier),
            lab_dates=found.lab_dates,
        )
    )
    facts = ClaimFacts(
        lines=found.lines,
        rooms=found.rooms,
        admitted=fraud.admitted,
        discharged=fraud.discharged,
        condition=found.condition,
        eyes=found.eyes,
        says_day_care=found.day_care,
        network=True,
    )
    policy = Policy(
        plan=truth["plan"],
        age=truth["age"],
        sum_insured=Decimal(truth["sum_insured"]),
        first_start=date(2015, 1, 1),
    )
    result = adjudicate(
        facts,
        policy,
        ruleset_for(date.fromisoformat(truth["admitted"])),
        fraud_flags=fraud.flags,
        issues=(*fraud.issues, *found.issues),
    )
    return found, fraud, result


def score(
    claim: dict[str, Any], llm: dict[str, PageReading] | None = None
) -> tuple[str, list[str]]:
    """`right`, `officer` (sent to a person) or `WRONG`, and what was not read correctly."""
    truth = claim["truth"]
    found, fraud, result = decide(claim, llm)

    billed = sum(amount for _, amount in truth["lines"])
    missed = []
    if squash(fraud.patient_name or "") != squash(truth["name"]):
        missed.append(f"name={fraud.patient_name!r}")
    if str(fraud.admitted) != truth["admitted"]:
        missed.append(f"admitted={fraud.admitted}")
    if truth["altered"] != "dates" and str(fraud.discharged) != truth["discharged"]:
        missed.append(f"discharged={fraud.discharged}")
    if found.diagnosis != truth["diagnosis"]:
        missed.append(f"diagnosis={found.diagnosis!r}")
    if found.total_billed != billed:
        missed.append(f"billed={found.total_billed}")
    if [(squash(x.description), int(x.amount)) for x in found.lines] != [
        (squash(item), amount) for item, amount in truth["lines"]
    ]:
        missed.append("lines")
    (room, *more) = found.rooms
    want = ("icu" if truth["icu"] else "normal", truth["rate"], truth["days"])
    if more or (room.room_type and room.room_type.value.lower(), room.rate, room.days) != want:
        missed.append("room")
    if (result.claim_type is ClaimType.DAYCARE) != truth["bill_no"].startswith("DC"):
        missed.append(f"type={result.claim_type}")
    flags_right = fraud.flags == ALTERED[truth["altered"]]
    if not missed and flags_right:
        return "right", []
    if fraud.flags and not set(fraud.flags) <= set(ALTERED[truth["altered"]]):
        missed.append(f"FALSE FLAG {[str(f) for f in fraud.flags]}")
        return "WRONG", missed
    return ("officer" if result.decision is Decision.QUERY else "WRONG"), missed or ["flag missed"]


def main() -> None:
    import sys

    claims = load(sys.argv[1])
    outcomes: Counter[str] = Counter()
    by_layout: dict[str, Counter[str]] = {}
    missed: Counter[str] = Counter()
    for name, claim in claims.items():
        outcome, notes = score(claim)
        outcomes[outcome] += 1
        by_layout.setdefault(claim["truth"]["layout"], Counter())[outcome] += 1
        missed.update(note.split("=")[0].split(" [")[0] for note in notes)
        if "-v" in sys.argv or outcome == "WRONG":
            print(name, outcome, notes)
    for layout, counts in by_layout.items():
        print(f"{layout:14}", dict(counts))
    print("total", dict(outcomes), "| not read:", dict(missed))


if __name__ == "__main__":
    main()
