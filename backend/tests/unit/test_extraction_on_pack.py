"""Saved OCR words of all 60 claims, through extraction, fraud checks and rules."""

import json
from functools import partial

import pytest

from app.db.models import Confidence
from app.domain.models import Decision
from app.extraction.reconcile import Extraction
from app.fraud.models import IndexedBill
from tests.claims import CLAIMS, FIXTURES, decide, extracted, llm_readings, received
from tests.unit.test_fraud_on_pack import EXPECTED
from tests.unit.test_rules_against_reference import GOLD, REFERENCE

CORE = json.loads((FIXTURES / "core_policies.json").read_text("utf-8"))


def both(claim_id: str) -> Extraction:
    return extracted(claim_id, llm=llm_readings(claim_id))


def index_before(claim_id: str) -> tuple[IndexedBill, ...]:
    return tuple(
        IndexedBill(claim_id=c, bill_no=CLAIMS[c]["bill"]["bill_no"], received_at=received(c))
        for c in CLAIMS
        if c < claim_id
    )


@pytest.mark.parametrize("read", [extracted, both], ids=["ocr only", "ocr and llm"])
@pytest.mark.parametrize("claim_id", CLAIMS)
def test_whole_decision(claim_id: str, read: partial[Extraction]) -> None:
    found = read(claim_id)
    claim = CLAIMS[claim_id]
    fraud, result = decide(claim_id, found, index_before(claim_id))
    assert found.issues == ()
    assert fraud.issues == ()
    assert fraud.flags == EXPECTED.get(claim_id, ())

    core = CORE[claim["policy_number"]]
    member = {
        "plan": claim["id_card"]["plan"],
        "age": int(core["Age"]),
        "sum_insured": int(core["SumInsured"]),
        "first_policy_start": core["FirstPolicyStartDate"],
    }
    expected = REFERENCE.adjudicate(claim_id, CLAIMS, member)
    assert (result.decision, result.payable, list(result.clauses)) == (
        expected["decision"],
        expected["payable_amount"],
        expected["policy_clauses"],
    )
    if gold := GOLD.get(claim_id):
        assert (result.decision, result.payable) == (gold["decision"], gold["payable_amount"])
        assert fraud.patient_name == gold["patient_name"]
        assert str(fraud.admitted) == gold["admission_date"]
        assert found.diagnosis == gold["diagnosis"]
        assert found.total_billed == gold["total_billed"]


def test_gold_discharge_dates() -> None:
    """CLM016 prints an impossible date, so gold's value for it is settled by the fraud check."""
    wrong = {}
    for claim_id, gold in GOLD.items():
        fraud, _ = decide(claim_id, both(claim_id), index_before(claim_id))
        if str(fraud.discharged) != gold["discharge_date"]:
            wrong[claim_id] = (str(fraud.discharged), gold["discharge_date"])
    assert wrong == {}


def test_agreement_is_high_confidence_with_a_box_on_every_value() -> None:
    ocr_only = ("procedure", "history", "collected", "hospital")
    for claim_id in CLAIMS:
        found = both(claim_id)
        printed = [v for v in found.values if v.name not in ocr_only]
        for value in printed:
            if claim_id in ("CLM009", "CLM048") and value.name == "patient_name":
                continue  # two handwritten names that OCR misreads
            assert value.confidence is Confidence.HIGH, (claim_id, value)
            assert value.box is not None, (claim_id, value)
        assert all(line.box for bill in found.bills for line in bill.lines)


def test_the_hospital_is_read_from_every_bill() -> None:
    found = {extracted(claim_id).hospital for claim_id in CLAIMS}
    assert found == {
        "Apollo Lite Clinic, Chennai",
        "City Care Hospital, Lucknow",
        "Lotus Eye Centre, Jaipur",
        "Medipoint Hospital, Bengaluru",
        "Shree Sai Nursing Home, Nagpur",
        "Sunrise Multispeciality Hospital, Pune",
    }
    assert not any(extracted(claim_id).day_care for claim_id in CLAIMS)


def test_a_bill_scanned_twice_is_one_bill() -> None:
    twice = [c for c in CLAIMS if list(CLAIMS[c]["doc_types"].values()).count("bill") == 2]
    assert len(twice) == 12
    for claim_id in twice:
        (bill,) = extracted(claim_id).bills
        assert len(bill.page_ids) == 2


def test_evidence_for_a_chosen_value() -> None:
    best = both("CLM001").chosen("patient_name", "Geeta Menon")
    assert best and best.confidence is Confidence.HIGH and best.box
    assert both("CLM001").chosen("patient_name", "Someone Else") is None


def test_ocr_alone_never_sends_a_clean_claim_to_an_officer() -> None:
    for claim_id in CLAIMS.keys() - EXPECTED.keys():
        _, result = decide(claim_id, extracted(claim_id))
        assert result.decision is not Decision.QUERY
