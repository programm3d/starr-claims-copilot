"""The pack's bills count as seen, without harming the pack's own claims."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import BillIndexRow, Claim
from app.seed import BILLS, seed_pack
from tests.integration.test_pipeline import FLAGGED, GOLD, Stack, stack
from tests.integration.test_workbench import case, login, queue
from tools import build_pack_bills

__all__ = ["stack"]  # the fixture


def test_the_file_is_up_to_date() -> None:
    assert BILLS.read_text("utf-8") == build_pack_bills.text()


def test_seeding_twice_adds_nothing(stack: Stack) -> None:
    assert seed_pack(stack.engine) == 60
    assert seed_pack(stack.engine) == 0
    with Session(stack.engine) as session:
        for table in (Claim, BillIndexRow):
            assert session.scalar(select(func.count()).select_from(table)) == 60


def test_a_new_claim_with_a_pack_bill_is_flagged(stack: Stack) -> None:
    seed_pack(stack.engine)
    result = stack.result("NEW-1", stack.files.urls("CLM010"), policy_number="STH2402960")
    assert (result["fraud_flags"], result["decision"]) == (["duplicate_bill"], "query")
    officer = login(stack, "asha")
    # The seeded claim has no documents, so there is nothing to open.
    assert case(officer, "NEW-1")["findings"][0]["other_claim"] is None
    assert [c["claim_id"] for c in queue(officer, include_decided=True)] == ["NEW-1"]
    with Session(stack.engine) as session:
        seeded = session.scalar(select(Claim.id).where(Claim.external_id == "CLM010"))
    assert officer.get(f"/api/claims/{seeded}").status_code == 404
    assert officer.post(f"/api/claims/{seeded}/claim").status_code == 404
    assert officer.post(f"/api/claims/{seeded}/reprocess").status_code == 404


@pytest.mark.parametrize("backwards", [False, True])
def test_pack_claims_keep_their_answers_in_any_order(stack: Stack, backwards: bool) -> None:
    seed_pack(stack.engine)
    ids = sorted({g["claim_id"] for g in GOLD} | FLAGGED.keys(), reverse=backwards)
    urls = {claim_id: stack.send(claim_id) for claim_id in ids}
    stack.work()
    results = {claim_id: stack.status(url)["result"] for claim_id, url in urls.items()}
    assert {c: r["fraud_flags"] for c, r in results.items() if r["fraud_flags"]} == FLAGGED
    for gold in GOLD:
        ours = results[gold["claim_id"]]
        assert (ours["decision"], ours["payable_amount"]) == (
            gold["decision"], gold["payable_amount"]
        )  # fmt: skip
