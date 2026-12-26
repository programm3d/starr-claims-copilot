"""Officers' decisions, from the workbench to the core, with the audit trail and the numbers."""

import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core_adapter.reconcile import core_steps
from app.db.models import (
    AuditEvent,
    Claim,
    CoreSubmission,
    FindingRow,
    OfficerDecision,
    Role,
    Run,
    SubmissionState,
)
from app.domain.models import Severity
from app.jobs.runner import Runner
from app.settings import Settings, get_settings
from tests.claims import CLAIMS
from tests.file_server import picture
from tests.integration.test_pipeline import Stack, stack
from tests.integration.test_workbench import JSON, case, login, officer, queue, send_files

__all__ = ["officer", "stack"]  # the fixtures
WHY = "Checked with the hospital by phone."


def work(stack: Stack) -> None:
    """Like `stack.work`, with the steps that talk to the core."""
    assert stack.pipeline.core
    steps = stack.pipeline.steps() | core_steps(stack.engine, stack.pipeline.core)
    stack.work(lambda _: Runner(stack.engine, steps))


def upload(stack: Stack, client: TestClient, claim_id: str = "CLM010") -> JSON:
    files = [(name, picture(f"{claim_id}/{name}")) for name in CLAIMS[claim_id]["doc_types"]]
    answer = send_files(client, files, CLAIMS[claim_id]["policy_number"])
    assert answer.status_code == 201, answer.text
    work(stack)
    return view(client, answer.json()["id"])


def view(client: TestClient, claim: str) -> JSON:
    answer = client.get(f"/api/claims/{claim}")
    assert answer.status_code == 200, answer.text
    body: JSON = answer.json()
    return body


def send(client: TestClient, found: JSON, **body: Any) -> Any:
    path = f"/api/claims/{found['id']}/decision"
    return client.post(path, json={"version": found["version"]} | body)


def override(client: TestClient, found: JSON, **changes: Any) -> Any:
    body = {"action": "override", "decision": "partial", "payable_amount": 40000, "reason": WHY}
    return send(client, found, **body | changes)


def sending_off(stack: Stack) -> None:
    app: Any = stack.http.app
    now = app.dependency_overrides[get_settings]()
    off = now.model_copy(update={"core_submit_enabled": False, "eval_auto_submit_to_core": True})
    app.dependency_overrides[get_settings] = lambda: off


def message(answer: Any) -> str:
    return str(answer.json()["error"]["message"])


def count(stack: Stack, table: type[Any]) -> int:
    with Session(stack.engine) as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


def test_upload_override_submit_reconcile_audit(stack: Stack, officer: TestClient) -> None:
    found = upload(stack, officer)
    line = next(i for i, x in enumerate(found["recommendation"]["lines"]) if x["payable"] != "0")
    before = found["recommendation"]["lines"][line]
    answer = override(
        officer,
        found,
        payable_amount=44045,
        line_overrides=[{"line": line, "payable": str(float(before["payable"]) - 100)}],
    )
    assert answer.status_code == 204, answer.text
    work(stack)

    sent = stack.core.submissions
    assert [(s.decision, s.amount) for s in sent] == [("PARTIAL", "44045")]
    assert sent[0].remarks == "Amount or decision changed by an officer."
    after = view(officer, found["id"])
    assert (after["status"], after["core"]["state"]) == ("decided", "confirmed")
    assert after["recommendation"] == found["recommendation"]  # kept next to the decision
    made = after["decision"]
    assert (made["action"], made["decision"], made["payable"]) == ("override", "partial", "44045")
    assert (made["officer"], made["reason"], made["can_change"]) == ("Asha", WHY, True)
    (change,) = made["line_changes"]
    assert (change["label"], change["before"]) == (before["label"], before["payable"])
    assert float(change["after"]) == float(before["payable"]) - 100

    answer = officer.get(f"/api/claims/{found['id']}/audit")
    events = answer.json()["events"]
    actions = [e["action"] for e in events]
    steps = [a for a in actions if a not in ("step.completed", "claim.viewed")]
    assert steps == [
        "claim.received", "claim.extracted", "policy.looked_up", "claim.adjudicated",
        "claim.decided", "core.submitted", "core.confirmed",
    ]  # fmt: skip
    decided = events[actions.index("claim.decided")]
    assert decided["actor"] == "Asha"
    assert (decided["before"]["decision"], decided["before"]["payable"]) == ("partial", 44145)
    assert (decided["after"]["payable"], decided["after"]["reason"]) == (44045, WHY)
    assert decided["after"]["line_changes"] == made["line_changes"]
    assert decided["ruleset_version"]
    file = officer.get(f"/api/claims/{found['id']}/audit", params={"download": True})
    assert file.json()["events"] == events
    assert "attachment" in file.headers["content-disposition"]


def test_accepting(stack: Stack, officer: TestClient) -> None:
    found = upload(stack, officer)
    assert found["decision"] is None
    assert send(officer, found, action="approve").status_code == 204
    after = view(officer, found["id"])
    made = after["decision"]
    assert (made["action"], made["decision"], made["payable"]) == ("approve", "partial", "44145")
    assert (made["reason"], made["line_changes"], after["mine"]) == (None, [], True)
    assert after["core"]["state"] == "pending"
    row = queue(officer, status="decided")[0]
    assert row["final"] == {"action": "approve", "decision": "partial", "payable": "44145"}
    assert send(officer, after, action="approve").status_code == 409


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"reason": None}, "reason"),
        ({"reason": "  too short   "}, "reason"),
        ({"decision": None}, "decision"),
        ({"payable_amount": None}, "amount"),
        ({"payable_amount": -1}, "payable_amount"),
        ({"payable_amount": 1.5}, "payable_amount"),
        ({"payable_amount": 68101}, "billed"),
        ({"payable_amount": 0}, "nothing"),
        ({"decision": "reject"}, "Reject"),
        ({"payable_amount": 44145}, "same"),
        ({"line_overrides": [{"line": 99, "payable": "1"}]}, "no such bill line"),
        ({"line_overrides": [{"line": 0, "payable": "1"}] * 2}, "twice"),
        ({"line_overrides": [{"line": 0, "payable": "999999"}]}, "billed"),
        ({"line_overrides": [{"line": 0, "payable": "-1"}]}, "payable"),
        ({"line_overrides": [{"line": 0, "payable": "0"}], "payable_amount": 68100}, "lines"),
        ({"action": "approve"}, "Accepting"),
    ],
)
def test_what_an_override_must_say(
    stack: Stack, officer: TestClient, changes: JSON, says: str
) -> None:
    stack.result("CLM010")
    found = case(officer, "CLM010")
    answer = override(officer, found, **changes)
    assert answer.status_code == 422, answer.text
    assert says in message(answer)
    assert count(stack, OfficerDecision) == 0
    assert case(officer, "CLM010")["status"] == "ready"


def test_two_officers_cannot_both_decide(stack: Stack, officer: TestClient) -> None:
    other = login(stack, "ravi")
    found = upload(stack, officer)
    start, answers = threading.Barrier(2), []

    def go(client: TestClient) -> None:
        start.wait()
        answers.append(send(client, found, action="approve").status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in (officer, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == [204, 409]
    assert count(stack, OfficerDecision) == count(stack, CoreSubmission) == 1


def test_a_claim_another_officer_has(stack: Stack, officer: TestClient) -> None:
    other = login(stack, "ravi")
    found = upload(stack, officer)
    assert officer.post(f"/api/claims/{found['id']}/claim").status_code == 204
    answer = send(other, found, action="approve")
    assert answer.status_code == 409
    assert "Another officer" in message(answer)


def test_a_recommendation_that_changed_unseen_is_not_accepted(
    stack: Stack, officer: TestClient
) -> None:
    """The officer's screen still shows the old one."""
    found = upload(stack, officer)
    assert officer.post(f"/api/claims/{found['id']}/reprocess").status_code == 204
    assert send(officer, found, action="approve").status_code == 409
    work(stack)
    answer = send(officer, found, action="approve")
    assert answer.status_code == 409
    assert "changed" in message(answer)
    assert send(officer, view(officer, found["id"]), action="approve").status_code == 204


def test_changing_a_decision(stack: Stack, officer: TestClient) -> None:
    other, admin = login(stack, "ravi"), login(stack, "boss", Role.ADMIN)
    found = upload(stack, officer)
    assert send(officer, found, action="approve").status_code == 204
    work(stack)
    now = view(other, found["id"])
    assert now["decision"]["can_change"] is False
    assert override(other, now).status_code == 403
    assert override(officer, now, payable_amount=44145).status_code == 422  # nothing changes
    assert override(officer, now, decision="query").status_code == 204
    now = view(admin, found["id"])
    assert override(admin, now, decision="reject", payable_amount=0).status_code == 204
    work(stack)
    assert [(s.decision, s.amount) for s in stack.core.submissions] == [
        ("PARTIAL", "44145"), ("REJECT", "0")
    ]  # fmt: skip
    assert len({s.request_id for s in stack.core.submissions}) == 2
    assert view(admin, found["id"])["core"]["state"] == "confirmed"


def test_paying_a_flagged_claim_needs_a_reason(stack: Stack, officer: TestClient) -> None:
    """A flag found after the recommendation counts too."""
    found = upload(stack, officer)
    with Session(stack.engine) as session, session.begin():
        session.add(
            FindingRow(
                run_id=session.scalars(select(Run.id)).one(),
                code="duplicate_bill",
                severity=Severity.FLAG,
                message="late",
            )
        )
    answer = send(officer, found, action="approve")
    assert answer.status_code == 422
    assert "flag" in message(answer)
    assert send(officer, found, action="approve", reason=WHY).status_code == 204
    assert view(officer, found["id"])["decision"]["reason"] == WHY


def test_the_graders_see_only_the_recommendation(stack: Stack, officer: TestClient) -> None:
    url = stack.send("CLM010")
    stack.work()
    before, found = stack.status(url), case(officer, "CLM010")
    assert found["sends_to_core"] is False
    assert override(officer, found).status_code == 204
    work(stack)
    assert stack.status(url) == before
    assert count(stack, CoreSubmission) == 0
    assert stack.core.calls["SubmitClaimDecision"] == 0
    after = case(officer, "CLM010")
    assert (after["status"], after["core"]) == ("decided", None)
    trail = officer.get(f"/api/claims/{found['id']}/audit").json()["events"]
    (decided,) = [event for event in trail if event["action"] == "claim.decided"]
    assert decided["after"]["sent_to_core"] is False


def test_eval_claims_can_be_sent_on_request(stack: Stack, officer: TestClient) -> None:
    app: Any = stack.http.app
    app.dependency_overrides[get_settings] = lambda: Settings(
        eval_hook_enabled=True,
        eval_auto_submit_to_core=True,
        public_base_url="https://claims.example/",
    )
    stack.result("CLM010")
    assert count(stack, CoreSubmission) == 0  # never without an officer
    officer = login(stack, "ravi")
    found = case(officer, "CLM010")
    assert found["sends_to_core"] is True
    assert send(officer, found, action="approve").status_code == 204
    work(stack)
    assert [s.claim_id for s in stack.core.submissions] == ["CLM010"]


@pytest.mark.parametrize("source", ["upload", "eval"])
def test_nothing_is_sent_when_sending_is_off(
    stack: Stack, officer: TestClient, source: str
) -> None:
    if source == "eval":
        stack.result("CLM010")
    found = upload(stack, officer) if source == "upload" else case(officer, "CLM010")
    sending_off(stack)
    found = view(officer, found["id"])
    assert found["sends_to_core"] is False
    assert found["policy"]["source"] == "core"  # members are still looked up
    assert send(officer, found, action="approve").status_code == 204
    assert override(officer, view(officer, found["id"])).status_code == 204
    work(stack)
    assert count(stack, CoreSubmission) == 0
    assert stack.core.calls["SubmitClaimDecision"] == 0
    after = view(officer, found["id"])
    assert (after["status"], after["core"]) == ("decided", None)
    trail = officer.get(f"/api/claims/{found['id']}/audit").json()["events"]
    decided = [event for event in trail if event["action"] == "claim.decided"]
    assert [event["after"]["sent_to_core"] for event in decided] == [False, False]


def test_a_failed_decision_is_not_sent_again_when_sending_is_off(
    stack: Stack, officer: TestClient
) -> None:
    found = upload(stack, officer)
    assert send(officer, found, action="approve").status_code == 204
    with Session(stack.engine) as session, session.begin():
        session.execute(update(CoreSubmission).values(state=SubmissionState.FAILED))
    sending_off(stack)
    assert view(officer, found["id"])["core"]["can_retry"] is False
    answer = officer.post(f"/api/claims/{found['id']}/core/retry")
    assert (answer.status_code, message(answer)) == (409, "Sending to the core is switched off.")


def test_new_files_for_a_decided_claim_open_it_again(stack: Stack, officer: TestClient) -> None:
    stack.result("CLM010")
    assert send(officer, case(officer, "CLM010"), action="approve").status_code == 204
    stack.result("CLM010", stack.files.urls("CLM010")[:-1])
    now = case(officer, "CLM010")
    assert (now["status"], now["decision"]["run"], now["run"]["number"]) == ("ready", 1, 2)
    assert queue(officer)[0]["final"] is None
    assert send(officer, now, action="approve").status_code == 204
    assert case(officer, "CLM010")["decision"]["run"] == 2


def test_what_cannot_be_decided(stack: Stack, officer: TestClient) -> None:
    stack.send("CLM010", [f"{stack.files.url}/missing/CLM010/x.pdf"])
    assert send(officer, case(officer, "CLM010"), action="approve").status_code == 409
    stack.work()
    assert send(officer, case(officer, "CLM010"), action="approve").status_code == 409
    assert send(officer, {"id": "0" * 32, "version": 1}, action="approve").status_code == 404
    assert officer.get(f"/api/claims/{'0' * 32}/audit").status_code == 404


def test_retry_after_the_core_failed(stack: Stack, officer: TestClient) -> None:
    found = upload(stack, officer)
    path = f"/api/claims/{found['id']}/core/retry"
    assert officer.post(path).status_code == 409
    assert send(officer, found, action="approve").status_code == 204
    assert officer.post(path).status_code == 409
    with Session(stack.engine) as session, session.begin():
        session.execute(update(CoreSubmission).values(state=SubmissionState.FAILED))
    assert view(officer, found["id"])["core"]["can_retry"] is True
    assert officer.post(path).status_code == 204
    work(stack)
    assert view(officer, found["id"])["core"] == {
        "state": "confirmed", "error": None, "can_retry": False,
        "reference_number": stack.core.submissions[0].reference,
    }  # fmt: skip
    assert len(stack.core.submissions) == 1
    with Session(stack.engine) as session:
        query = select(AuditEvent.actor).where(AuditEvent.action == "core.retry_requested")
        assert session.scalars(query).one().startswith("user:")


def test_metrics_and_overrides(stack: Stack, officer: TestClient) -> None:
    empty = officer.get("/api/metrics").json()
    assert (empty["decided"], empty["turnaround_seconds"]["median"]) == (0, None)
    assert (empty["accepted_share"], empty["cost_inr_per_claim"]) == (None, None)

    accepted, changed = upload(stack, officer), upload(stack, officer, "CLM001")
    stack.result("CLM008")
    assert send(officer, accepted, action="approve").status_code == 204
    pays = int(changed["recommendation"]["payable"]) - 1
    assert override(officer, changed, payable_amount=pays).status_code == 204
    assert override(officer, case(officer, "CLM008"), payable_amount=5).status_code == 204

    numbers = officer.get("/api/metrics").json()
    assert (numbers["received"], numbers["decided"], numbers["accepted_share"]) == (2, 2, 0.5)
    assert numbers["turnaround_seconds"]["median"] > 0
    assert numbers["turnaround_seconds"]["p90"] >= numbers["turnaround_seconds"]["median"]
    assert numbers["flags"] == {"paid": 0, "rejected": 0, "query": 0}
    steps = {step["step"]: step for step in numbers["steps"]}
    assert steps["extract"]["count"] == 2
    assert steps["extract"]["median_ms"] is not None
    assert numbers["cost_inr_per_claim"] == "0.00"
    assert numbers["waiting_jobs"] >= 2  # both decisions wait for the core
    with Session(stack.engine) as session, session.begin():  # like a seeded claim sent again
        old = update(Claim).where(Claim.external_id == "CLM008")
        session.execute(old.values(received_at=datetime(2026, 12, 1, tzinfo=UTC)))
    everything = officer.get("/api/metrics", params={"include_eval": True}).json()
    assert everything["turnaround_seconds"]["p90"] < 3600
    assert (everything["received"], everything["flags"]["paid"]) == (3, 1)
    assert {"from": "query", "to": "partial", "count": 1} in everything["overrides"]

    listed = officer.get("/api/overrides").json()["overrides"]
    assert [row["claim_id"] for row in listed] == ["CLM008", changed["claim_id"]]
    assert listed[0]["recommended"]["decision"] == "query"
    assert (listed[0]["final"], listed[0]["reason"], listed[0]["officer"]) == (
        {"decision": "partial", "payable": "5"}, WHY, "Asha"
    )  # fmt: skip
