"""Puts claims through reading, fraud checks and rules, and pairs each answer with the truth.

The truth of the pack is gold for 20 claims and our own transcription for the other 40. For made-up
claims it is what was drawn. Amounts and decisions that gold does not give come from
reference/rules_reference.py, which was written apart from the engine.
"""

import importlib.util
import json
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import partial
from types import ModuleType
from typing import Any

from app.domain.models import Adjudication
from app.extraction import ocr
from app.extraction.extract import PageInput, extract
from app.extraction.files import render
from app.extraction.reconcile import Extraction
from app.fraud.models import FraudResult, IndexedBill
from app.llm.base import Llm
from app.rules.catalog import item_category
from app.rules.ruleset import latest_ruleset
from tests import claims as pack
from tests import layouts
from tools.metrics import Answer, Case
from tools.save_ocr import CLAIMS as SCANS
from tools.save_ocr import REPO

GOLD: dict[str, Any] = {
    row["claim_id"]: row
    for row in json.loads(
        (REPO / "1797832538736-starr_claims_v1" / "gold_set_20.json").read_text("utf-8")
    )
}


def _load_reference() -> ModuleType:
    path = REPO / "reference" / "rules_reference.py"
    spec = importlib.util.spec_from_file_location("rules_reference", path)
    assert spec and spec.loader  # noqa: S101
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REFERENCE = _load_reference()


def pack_cases() -> dict[str, list[Case]]:
    """All 60 claims from saved OCR words, in the order of their numbers."""
    cases: dict[str, list[Case]] = {"pack_gold": [], "pack_others": []}
    index: list[IndexedBill] = []
    for name in pack.CLAIMS:
        found = pack.extracted(name)
        fraud, made = pack.decide(name, found, tuple(index))
        index += _bills(name, found, pack.received(name))
        case = Case(name, pack_truth(name), _ours(found, fraud, made))
        cases["pack_gold" if name in GOLD else "pack_others"].append(case)
    return cases


def pack_truth(name: str) -> Answer:
    claim = pack.CLAIMS[name]
    core = pack.CORE[claim["policy_number"]]
    member = {
        "plan": latest_ruleset().plan_for_core_code(core["Plan"]),
        "age": int(core["Age"]),
        "sum_insured": int(core["SumInsured"]),
        "first_policy_start": core["FirstPolicyStartDate"],
    }
    lines = [(row["item"], row["amount"]) for row in claim["bill"]["lines"]]
    # For the 20 gold claims the values of the client replace ours.
    return _truth(
        REFERENCE.adjudicate(name, pack.CLAIMS, member) | GOLD.get(name, {}),
        [(item_category(item).value, amount) for item, amount in lines],
    )


def made_up_cases(which: str) -> list[Case]:
    """One set of tools/new_layouts.py, from saved OCR words, in the order they were drawn."""
    drawn = layouts.load(which)
    names = {name: f"{number:03}" for number, name in enumerate(drawn)}
    as_claims = {names[name]: _as_transcribed(claim["truth"]) for name, claim in drawn.items()}
    cases = []
    index: list[IndexedBill] = []
    for number, (name, claim) in enumerate(drawn.items()):
        truth, received = claim["truth"], layouts.START + timedelta(minutes=number)
        found, fraud, made = layouts.decide(claim, None, name, index, received)
        index += _bills(name, found, received)
        member = {
            "plan": truth["plan"],
            "age": truth["age"],
            "sum_insured": truth["sum_insured"],
            "first_policy_start": "2015-01-01",
            "network": True,
        }
        lines = as_claims[names[name]]["bill"]["lines"]
        expected = _truth(
            REFERENCE.adjudicate(names[name], as_claims, member),
            [(item_category(row["item"]).value, row["amount"]) for row in lines],
        )
        cases.append(Case(name, expected, _ours(found, fraud, made)))
    return cases


def _as_transcribed(truth: dict[str, Any]) -> dict[str, Any]:
    """A drawn claim in the form of fixtures/transcribed_claims.json."""
    items = truth.get("usual_names") or [item for item, _ in truth["lines"]]
    amounts = [amount for _, amount in truth["lines"]]
    stay = {key: truth[key] for key in ("admitted", "discharged", "age")}
    return {
        "bill": stay
        | {
            "bill_no": truth["bill_no"],
            "patient": truth["name"],
            "lines": [
                {"item": item, "amount": amount}
                for item, amount in zip(items, amounts, strict=True)
            ],
            "printed_total": truth["printed_total"],
            "room_type": "ICU" if truth["icu"] else "normal",
            "room_rate": truth["rate"],
            "room_days": truth["days"],
        },
        "discharge": stay
        | {
            "patient": truth.get("summary_name", truth["name"]),
            "age": truth.get("summary_age", truth["age"]),
            "diagnosis": truth["diagnosis"],
            "day_care": truth["bill_no"].startswith("DC"),
        },
        "id_card": {"member": truth["name"], "dob": truth["dob"]},
    }


def _truth(expected: dict[str, Any], lines: list[tuple[str, int]]) -> Answer:
    names = ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")
    return Answer(
        fields={name: expected[name] for name in names},
        lines=tuple(lines),
        decision=expected["decision"],
        payable=expected["payable_amount"],
        clauses=tuple(expected["policy_clauses"]),
        flags=tuple(expected["fraud_flags"]),
    )


def _ours(found: Extraction, fraud: FraudResult, made: Adjudication) -> Answer:
    def text(day: date | None) -> str | None:
        return day.isoformat() if day else None

    return Answer(
        fields={
            "patient_name": fraud.patient_name,
            "admission_date": text(fraud.admitted),
            "discharge_date": text(fraud.discharged),
            "diagnosis": found.diagnosis,
            "total_billed": found.total_billed,
        },
        lines=tuple((line.category.value, int(line.amount)) for line in found.lines),
        decision=made.decision.value,
        payable=made.payable,
        clauses=made.clauses,
        flags=tuple(flag.value for flag in made.fraud_flags),
    )


def _bills(name: str, found: Extraction, received: datetime) -> list[IndexedBill]:
    return [
        IndexedBill(claim_id=name, bill_no=bill.bill_no, received_at=received)
        for bill in found.bill_readings
        if bill.bill_no
    ]


def scanned_cases(names: Sequence[str], llm: Llm | None) -> Iterator[Case]:
    """The scans themselves, one claim after another, with the time of every step.

    Leaves out what depends on the network: downloading the files and asking the core.
    """
    index: list[IndexedBill] = []
    for name in names:
        seconds: dict[str, float] = {}

        @contextmanager
        def timed(step: str, into: dict[str, float] = seconds) -> Iterator[None]:
            started = time.perf_counter()
            yield
            into[step] = time.perf_counter() - started

        claim = pack.CLAIMS[name]
        with timed("open files"):
            images = {
                file: render((SCANS / name / file).read_bytes())[0].image
                for file in claim["doc_types"]
            }
        with timed("read pages"):
            pages = [
                PageInput(file, partial(images.__getitem__, file), ocr.read(images[file]))
                for file in images
            ]
        with timed("find values"):
            extracted = extract(claim["policy_number"], pages, llm)
        with timed("check and decide"):
            fraud, made = pack.decide(name, extracted.result, tuple(index))
        index += _bills(name, extracted.result, pack.received(name))
        if extracted.llm_error:
            print(f"{name}: read without the LLM, {extracted.llm_error}")
        yield Case(
            name,
            pack_truth(name),
            _ours(extracted.result, fraud, made),
            seconds,
            float(extracted.cost_inr),
        )
