"""Day care, the network co-pay and the switch of rules, from the files to the officer."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import AdjudicationRow, Claim, Hospital, Run
from tests.file_server import NEW, picture
from tests.integration.test_decisions import message, send, view, work
from tests.integration.test_explanations import Explainer, use
from tests.integration.test_pipeline import Stack, stack
from tests.integration.test_workbench import JSON, case, login, officer, queue, send_files

__all__ = ["officer", "stack"]  # the fixtures
CHEMO, TONSILS = "care_field_2", "care_story_4"
"""₹45,230 under Senior Care, and ₹68,440 under Family Floater with a room above its limit."""


@pytest.fixture(autouse=True)
def members(stack: Stack) -> Iterator[None]:
    for name in (CHEMO, TONSILS):
        truth = NEW[name]
        stack.core.policies[truth["policy_number"]] = {
            "PolicyNumber": truth["policy_number"],
            "Plan": {"Starr Senior Care": "SENIOR", "Starr Family Floater": "FAMILY"}[
                truth["plan"]
            ],
            "MemberName": truth["name"],
            "Age": str(truth["age"]),
            "Gender": "F",
            "DateOfBirth": truth["dob"],
            "SumInsured": str(truth["sum_insured"]),
            "FirstPolicyStartDate": "2020-01-01",
        }
    yield


def result(stack: Stack, name: str, network: bool | None) -> JSON:
    policy = NEW[name]["policy_number"]
    found: JSON = stack.result(name, policy_number=policy, network=network)
    return found


def upload(stack: Stack, client: TestClient, name: str) -> JSON:
    files = [(f"{page}.png", picture(f"{name}/{page}")) for page in ("bill", "discharge", "id")]
    answer = send_files(client, files, NEW[name]["policy_number"])
    assert answer.status_code == 201, answer.text
    work(stack)
    return view(client, answer.json()["id"])


def set_network(client: TestClient, claim: JSON, network: Any) -> Any:
    return client.put(f"/api/claims/{claim['id']}/network", json={"network": network})


def totals(claim: JSON) -> tuple[str, str]:
    made = claim["recommendation"]
    return made["decision"], made["payable"]


def test_the_hook(stack: Stack) -> None:
    made = result(stack, TONSILS, network=True)
    assert (made["claim_type"], made["decision"]) == ("daycare", "approve")
    assert (made["payable_amount"], made["policy_clauses"]) == (68440, [])
    made = result(stack, CHEMO, network=False)
    assert (made["claim_type"], made["decision"]) == ("daycare", "partial")
    assert (made["payable_amount"], made["policy_clauses"]) == (31661, ["1.2", "6.1"])
    assert "limited to 30%" in made["lines"][-1]["reason"]
    assert sum(line["payable"] for line in made["lines"]) == 31661


def test_nothing_is_explained_when_no_clause_applies(stack: Stack) -> None:
    llm = Explainer()
    use(stack, llm)
    assert result(stack, TONSILS, network=True)["policy_clauses"] == []
    assert llm.asked == []
    assert result(stack, CHEMO, network=False)["policy_clauses"] == ["1.2", "6.1"]
    assert set(llm.asked[0]["clauses"]) == {"1.2", "6.1"}


def test_an_unknown_network_is_set_by_the_officer(stack: Stack, officer: TestClient) -> None:
    found = upload(stack, officer, CHEMO)
    assert (found["network"], found["network_source"], found["can_set_network"]) == (
        None, None, True
    )  # fmt: skip
    assert found["recommendation"]["decision"] == "query"
    assert "network_unknown" in {finding["code"] for finding in found["findings"]}
    fields = {f["name"]: f for f in found["fields"] if f["chosen"]}
    assert fields["hospital"]["value"].startswith("Sahyadri Arogya Hospital")
    assert fields["day_care"]["box"]
    assert set_network(officer, found, None).status_code == 422

    answer = set_network(officer, found, False)
    assert answer.status_code == 204, answer.text
    after = view(officer, found["id"])
    assert (after["network"], after["network_source"]) == (False, "officer")
    assert totals(after) == ("partial", "31661")
    assert after["recommendation"]["reason"] == (
        "Day-care claim: the discharge summary says so. ₹31,661 of ₹45,230 is payable."
    )
    assert set(after["recommendation"]["clauses"]) == {"1.2", "6.1"}
    assert send(officer, found, action="approve").status_code == 409  # not what they saw

    events = officer.get(f"/api/claims/{found['id']}/audit").json()["events"]
    (event,) = [e for e in events if e["action"] == "claim.network_set"]
    assert (event["actor"], event["before"]) == ("Asha", {"network": None})
    assert event["after"]["network"] is False
    assert [e["action"] for e in events].count("claim.adjudicated") == 2

    assert send(officer, after, action="approve").status_code == 204
    work(stack)
    assert [(s.amount, s.remarks[:15]) for s in stack.core.submissions] == [
        ("31661", "Day-care claim.")
    ]
    assert "decision" in message(set_network(officer, found, True))


def test_the_next_claim_takes_it_from_the_hospital(stack: Stack, officer: TestClient) -> None:
    first = upload(stack, officer, CHEMO)
    assert set_network(officer, first, False).status_code == 204
    second = upload(stack, officer, TONSILS)
    assert (second["network"], second["network_source"]) == (False, "hospital")
    assert totals(second) == ("partial", "58174")
    # A mistake can be put right, on this claim and for later ones. Others keep what they have.
    assert set_network(officer, second, True).status_code == 204
    assert totals(view(officer, second["id"])) == ("approve", "68440")
    assert totals(view(officer, first["id"])) == ("partial", "31661")
    with Session(stack.engine) as session:
        assert [hospital.network for hospital in session.scalars(select(Hospital))] == [True]
    # Processing again keeps what the officer said.
    assert officer.post(f"/api/claims/{first['id']}/reprocess").status_code == 204
    work(stack)
    again = view(officer, first["id"])
    assert (again["network_source"], totals(again)) == ("officer", ("partial", "31661"))


def test_who_may_not_set_it(stack: Stack, officer: TestClient) -> None:
    result(stack, TONSILS, network=True)
    sent = case(officer, TONSILS)
    assert (sent["network_source"], sent["can_set_network"]) == ("request", False)
    assert set_network(officer, sent, False).status_code == 409
    assert case(officer, TONSILS)["recommendation"]["payable"] == "68440"

    found = upload(stack, officer, CHEMO)
    assert officer.post(f"/api/claims/{found['id']}/claim").status_code == 204
    other = login(stack, "ravi")
    assert view(other, found["id"])["can_set_network"] is False
    assert "Another officer" in message(set_network(other, found, False))


def test_claims_in_the_queue_during_the_switch(stack: Stack, officer: TestClient) -> None:
    """Made by the version before: no type, no reason, and 2026 rules for every date."""
    result(stack, TONSILS, network=True)
    stack.result("CLM010")
    with Session(stack.engine) as session, session.begin():
        for made in session.scalars(select(AdjudicationRow)):
            made.trace = {k: v for k, v in made.trace.items() if k not in ("claim_type", "reason")}
            made.ruleset_version = "2026.1"
        for run in session.scalars(select(Run)):
            assert run.facts
            run.facts = {k: v for k, v in run.facts.items() if k not in ("day_care", "hospital")}
        session.execute(update(Claim).values(network_source=None, network=None))

    old, new = case(officer, "CLM010"), case(officer, TONSILS)
    for claim in (old, new):
        made = claim["recommendation"]
        assert (made["claim_type"], made["reason"]) == ("inpatient", None)
    # Admitted in 2026: nothing changes for it.
    assert send(officer, old, action="approve").status_code == 204
    # Admitted in 2027: not with the old rules.
    answer = send(officer, new, action="approve")
    assert answer.status_code == 409
    assert "Process again" in message(answer)
    assert officer.post(f"/api/claims/{new['id']}/reprocess").status_code == 204
    stack.work()
    assert set_network(officer, new, True).status_code == 204
    done = view(officer, new["id"])
    assert (done["recommendation"]["claim_type"], totals(done)) == ("daycare", ("approve", "68440"))
    assert send(officer, done, action="approve").status_code == 204
    assert [claim["status"] for claim in queue(officer, status="decided")] == ["decided"] * 2
