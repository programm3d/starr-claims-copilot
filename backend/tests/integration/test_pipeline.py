"""Claims from the test hook to the result: real queue, database, downloads and rules."""

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, func, select, update
from sqlalchemy.orm import Session

from app.core_adapter.client import CoreClient
from app.db.models import (
    AdjudicationRow,
    AuditEvent,
    BillIndexRow,
    BillLine,
    Claim,
    ClaimSource,
    ClaimStatus,
    CoreSubmission,
    Document,
    ExtractedField,
    FindingRow,
    Job,
    JobState,
    Page,
    PolicyRecord,
    Run,
)
from app.db.session import get_engine
from app.extraction import ocr
from app.extraction.files import to_png
from app.jobs import decision, pipeline
from app.jobs.pipeline import DECIDE, DOWNLOAD, OUTPUTS, Pipeline
from app.jobs.runner import Runner
from app.llm.base import LlmError
from app.main import create_app
from app.settings import Settings, get_settings
from app.storage import Storage
from tests.claims import CLAIMS, CORE
from tests.fake_core import PASSWORD, USERNAME, FakeCore
from tests.file_server import FileServer, read

GOLD = json.loads(
    (Path(__file__).parents[3] / "1797832538736-starr_claims_v1" / "gold_set_20.json").read_text(
        "utf-8"
    )
)
FLAGGED = {
    "CLM008": ["total_mismatch"],
    "CLM016": ["impossible_dates"],
    "CLM023": ["name_age_mismatch"],
    "CLM032": ["duplicate_bill"],
    "CLM041": ["total_mismatch"],
    "CLM049": ["name_age_mismatch"],
    "CLM056": ["duplicate_bill"],
}
FIELDS = set(OUTPUTS)


@dataclass
class Stack:
    engine: Engine
    http: TestClient
    files: FileServer
    core: FakeCore
    pipeline: Pipeline

    def send(self, claim_id: str, files: list[str] | None = None, **changes: Any) -> str:
        body = {
            "claim_id": claim_id,
            "policy_number": CLAIMS.get(claim_id, CLAIMS["CLM001"])["policy_number"],
            "files": self.files.urls(claim_id) if files is None else files,
            "network": True,
        }
        response = self.http.post("/api/eval/claims", json=body | changes)
        assert response.status_code == 200, response.text
        assert list(response.json()) == ["status_url"]
        url: str = response.json()["status_url"]
        assert url.startswith("https://claims.example/api/eval/claims/")
        return url.removeprefix("https://claims.example")

    def status(self, url: str) -> dict[str, Any]:
        response = self.http.get(url)
        assert response.status_code == 200
        answer: dict[str, Any] = response.json()
        return answer

    def work(self, only: Callable[[Runner], Runner] = lambda r: r) -> None:
        """Until the queue is empty, without waiting for backoff."""
        runner = only(Runner(self.engine, self.pipeline.steps()))
        for _ in range(2000):
            with self.engine.begin() as connection:
                connection.execute(
                    update(Job).where(Job.state == JobState.QUEUED).values(run_after=func.now())
                )
            if not runner.run_one():
                return
        raise AssertionError("the queue never became empty")

    def result(self, claim_id: str, files: list[str] | None = None, **changes: Any) -> Any:
        url = self.send(claim_id, files, **changes)
        self.work()
        answer = self.status(url)
        assert answer["status"] == "ready", answer
        return answer["result"]

    def codes(self, claim_id: str) -> set[str]:
        """Everything the officer is told about the latest run."""
        with Session(self.engine) as session:
            claim = session.scalars(select(Claim).where(Claim.external_id == claim_id)).one()
            run = session.scalars(
                select(Run).where(Run.claim_id == claim.id).order_by(Run.number.desc())
            ).first()
            assert run
            found = set(session.scalars(select(FindingRow.code).where(FindingRow.run_id == run.id)))
            made = session.scalars(
                select(AdjudicationRow)
                .where(AdjudicationRow.run_id == run.id)
                .order_by(AdjudicationRow.id.desc())
            ).first()
            assert made
            return found | {issue["code"] for issue in made.trace["issues"]}


@pytest.fixture
def stack(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Stack]:
    monkeypatch.setattr(ocr, "read", read)
    app = create_app()
    app.dependency_overrides[get_engine] = lambda: engine
    app.dependency_overrides[get_settings] = lambda: Settings(
        eval_hook_enabled=True, public_base_url="https://claims.example/"
    )
    with FileServer() as files, FakeCore(policies=CORE) as core:
        client = CoreClient(core.url, USERNAME, PASSWORD, sleep=lambda _: None)
        steps = Pipeline(
            engine=engine,
            storage=Storage(tmp_path),
            llm=None,
            core=client,
            allow_private_downloads=True,
            pauses=(0.0, 0.0),
            policy_seconds=2,
        )
        yield Stack(engine, TestClient(app), files, core, steps)


# The contract


def test_the_frozen_contract(stack: Stack) -> None:
    url = stack.send("CLM010")
    assert stack.status(url) == {"status": "queued", "result": None}
    stack.work()
    answer = stack.status(url)
    assert set(answer) == {"status", "result"}
    result = answer["result"]
    assert set(result) == {
        "decision", "payable_amount", "claim_type", "fields", "fraud_flags", "policy_clauses",
        "lines",
    }  # fmt: skip
    assert (result["decision"], result["claim_type"]) == ("partial", "inpatient")
    assert (type(result["payable_amount"]), result["payable_amount"]) == (int, 44145)
    assert set(result["fields"]) == FIELDS
    assert type(result["fields"]["total_billed"]) is int
    assert result["fraud_flags"] == []
    assert sum(line["payable"] for line in result["lines"]) == 44145
    assert all(line["reason"] for line in result["lines"])


def test_the_hook_is_off_by_default() -> None:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings()
    http = TestClient(app)
    assert http.post("/api/eval/claims", json={}).status_code == 404
    assert http.get(f"/api/eval/claims/{'0' * 32}/status").status_code == 404


@pytest.mark.parametrize("change", [{"claim_id": " "}, {"files": None}, {"policy_number": None}])
def test_a_wrong_request_is_explained(stack: Stack, change: dict[str, Any]) -> None:
    body = {"claim_id": "X", "policy_number": "STH1", "files": []} | change
    response = stack.http.post("/api/eval/claims", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert next(iter(change)) in response.json()["error"]["message"]


def test_unknown_run(stack: Stack) -> None:
    unknown = "/api/eval/claims/00000000-0000-0000-0000-000000000000/status"
    assert stack.http.get(unknown).status_code == 404


# Right answers


def test_the_whole_pack_in_order(stack: Stack) -> None:
    urls = {claim_id: stack.send(claim_id) for claim_id in sorted(CLAIMS)}
    stack.work()
    results = {claim_id: stack.status(url)["result"] for claim_id, url in urls.items()}
    flags = {claim_id: r["fraud_flags"] for claim_id, r in results.items() if r["fraud_flags"]}
    assert flags == FLAGGED
    wrong = []
    for gold in GOLD:
        ours = results[gold["claim_id"]]
        flat = ours | ours["fields"]
        for key in ("decision", "payable_amount", "policy_clauses", *OUTPUTS):
            if flat[key] != gold[key]:
                wrong.append((gold["claim_id"], key, flat[key], gold[key]))
    assert len(GOLD) == 20
    assert wrong == []
    with Session(stack.engine) as session:
        assert session.scalar(select(func.count()).select_from(CoreSubmission)) == 0
        done = select(func.count()).where(AuditEvent.action == "claim.adjudicated")
        assert session.scalar(done) == 60
        chosen = select(func.count()).where(ExtractedField.chosen, ExtractedField.name.in_(OUTPUTS))
        assert session.scalar(chosen) == 300


def test_every_value_and_line_has_its_source(stack: Stack) -> None:
    stack.result("CLM001")
    with Session(stack.engine) as session:
        for field in session.scalars(select(ExtractedField).where(ExtractedField.chosen)):
            assert field.method == "derived" or (field.page_id and field.bbox), field.name
        lines = session.scalars(select(BillLine)).all()
        assert len(lines) == len(CLAIMS["CLM001"]["bill"]["lines"])
        assert all(line.page_id and line.bbox for line in lines)
        page = session.scalars(select(Page)).first()
        assert page and page.image_key
        assert stack.pipeline.storage.get(page.image_key).startswith(b"\xff\xd8\xff")


def test_ten_claims_at_once_all_get_ready(stack: Stack) -> None:
    urls = {c: stack.send(c) for c in sorted(CLAIMS)[:10]}
    failures: list[BaseException] = []

    def worker() -> None:
        runner = Runner(stack.engine, stack.pipeline.steps())
        idle = 0
        try:
            while idle < 10:
                idle = 0 if runner.run_one() else idle + 1
                if idle:
                    threading.Event().wait(0.05)
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failures == []
    answers = {c: stack.status(url) for c, url in urls.items()}
    assert {a["status"] for a in answers.values()} == {"ready"}
    assert answers["CLM010"]["result"]["payable_amount"] == 44145


# Sending again, and bills used twice


def test_same_request_same_run(stack: Stack) -> None:
    url = stack.send("CLM004")
    assert stack.send("CLM004") == url
    stack.work()
    assert stack.send("CLM004") == url
    with Session(stack.engine) as session:
        assert session.scalar(select(func.count()).select_from(Run)) == 1


def test_two_identical_requests_at_once(stack: Stack) -> None:
    urls: list[str] = []
    threads = [threading.Thread(target=lambda: urls.append(stack.send("CLM004"))) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(urls) == 6
    assert len(set(urls)) == 1


def test_different_files_start_a_new_run_without_a_false_duplicate(stack: Stack) -> None:
    first = stack.send("CLM004")
    stack.work()
    with Session(stack.engine) as session:
        received = session.scalars(select(Claim.received_at)).one()
    files = stack.files.urls("CLM004")
    second = stack.send("CLM004", [*files, files[0]])
    assert second != first
    assert stack.status(second)["status"] == "queued"
    assert stack.status(first)["status"] == "ready"
    stack.work()
    assert stack.status(second)["result"]["fraud_flags"] == []
    with Session(stack.engine) as session:
        claim = session.scalars(select(Claim)).one()
        assert (claim.received_at, claim.status) == (received, ClaimStatus.READY)
        assert claim.source is ClaimSource.EVAL


def test_an_old_run_that_ends_late_does_not_touch_the_claim(stack: Stack) -> None:
    old = stack.send("CLM004")
    new = stack.send("CLM004", stack.files.urls("CLM005"), policy_number="STH2400111")
    stack.work()
    assert {stack.status(url)["status"] for url in (old, new)} == {"ready"}
    with Session(stack.engine) as session:
        numbers = set(session.scalars(select(BillIndexRow.bill_no)))
    assert numbers == {CLAIMS["CLM005"]["bill"]["bill_no"].upper().replace(" ", "")}


def test_a_reused_bill_flags_whoever_came_second(stack: Stack) -> None:
    assert stack.result("CLM032")["fraud_flags"] == []
    assert stack.result("CLM004")["fraud_flags"] == ["duplicate_bill"]


def test_the_later_claim_is_flagged_even_if_it_is_read_first(stack: Stack) -> None:
    first, second = stack.send("CLM004"), stack.send("CLM032")
    with Session(stack.engine) as session, session.begin():
        claim_id = session.scalars(select(Claim.id).where(Claim.external_id == "CLM004")).one()
        session.execute(
            update(Job)
            .where(Job.claim_id == claim_id)
            .values(run_after=func.now() + func.make_interval(0, 0, 0, 0, 1))
        )
    runner = Runner(stack.engine, stack.pipeline.steps())
    while runner.run_one():
        pass
    assert stack.status(second)["result"]["fraud_flags"] == []
    stack.work()
    assert stack.status(first)["result"]["fraud_flags"] == []
    late = stack.status(second)["result"]
    assert (late["fraud_flags"], late["decision"]) == (["duplicate_bill"], "query")


# Files that cannot be used


@pytest.mark.parametrize(
    ("fault", "code"),
    [("missing", "file_unreachable"), ("text", "file_unreadable"), ("damaged", "file_unreadable")],
)
def test_one_bad_file_goes_to_an_officer(stack: Stack, fault: str, code: str) -> None:
    good = stack.files.urls("CLM010")
    result = stack.result("CLM010", [*good, f"{stack.files.url}/{fault}/CLM010/x.pdf"])
    assert (result["decision"], result["payable_amount"]) == ("query", 44145)
    assert code in stack.codes("CLM010")


def test_a_busy_file_server_is_tried_again(stack: Stack) -> None:
    files = [url.replace("/CLM010/", "/busy-once/CLM010/") for url in stack.files.urls("CLM010")]
    assert stack.result("CLM010", files)["decision"] == "partial"


@pytest.mark.parametrize("files", [[], ["missing/CLM001/a.pdf", "text/CLM001/b.pdf"]])
def test_no_readable_file_is_the_only_failure(stack: Stack, files: list[str]) -> None:
    url = stack.send("CLM001", [f"{stack.files.url}/{name}" for name in files])
    stack.work()
    answer = stack.status(url)
    assert set(answer) == {"status", "result", "error"}
    assert (answer["status"], answer["result"]) == ("failed", None)
    assert stack.files.url not in answer["error"]
    # After a failure the same request may be tried again.
    assert stack.send("CLM001", [f"{stack.files.url}/{name}" for name in files]) != url


def test_private_addresses_are_blocked_outside_tests(stack: Stack) -> None:
    stack.pipeline = replace(stack.pipeline, allow_private_downloads=False)
    url = stack.send("CLM001")
    stack.work()
    assert stack.status(url)["status"] == "failed"
    assert stack.files.hits.total() == 0


# Outages


def all_busy(stack: Stack) -> None:
    stack.core.script = ["busy"] * 1000


def core_not_set(stack: Stack) -> None:
    stack.pipeline = replace(stack.pipeline, core=None)


def policy_unknown(stack: Stack) -> None:
    stack.core.policies = {}


@pytest.mark.parametrize("outage", [all_busy, core_not_set, policy_unknown])
def test_without_the_core_the_id_card_is_used(
    stack: Stack, outage: Callable[[Stack], None]
) -> None:
    outage(stack)
    result = stack.result("CLM010")
    assert (result["decision"], result["payable_amount"]) == ("query", 44145)
    assert {"policy_unverified", "policy_start_unknown"} <= stack.codes("CLM010")


def test_without_the_core_an_old_copy_is_better_than_the_card(stack: Stack) -> None:
    stack.result("CLM010")
    with Session(stack.engine) as session, session.begin():
        session.execute(
            update(PolicyRecord).values(fetched_at=func.now() - func.make_interval(0, 0, 0, 3))
        )
    all_busy(stack)
    files = stack.files.urls("CLM010")
    assert stack.result("CLM010", files[::-1])["decision"] == "query"
    assert "policy_unverified" in stack.codes("CLM010")
    assert "policy_start_unknown" not in stack.codes("CLM010")


def test_the_core_is_asked_once_per_policy(stack: Stack) -> None:
    files = stack.files.urls("CLM010")
    for order in (files, files[::-1]):
        stack.result("CLM010", order)
    assert stack.core.calls["GetPolicy"] == 1


def test_without_the_llm_ocr_goes_on_alone(stack: Stack) -> None:
    class Down:
        def ask(self, *_: Any, **__: Any) -> Any:
            raise LlmError("busy")

    stack.pipeline = replace(stack.pipeline, llm=Down())
    assert stack.result("CLM010")["decision"] == "partial"
    assert "llm_unavailable" in stack.codes("CLM010")


@pytest.mark.parametrize("broken", ["classify", "extract", "policy_lookup", "decide"])
def test_a_step_that_always_breaks_ends_with_an_officer(stack: Stack, broken: str) -> None:
    def explode(_job: Any) -> Any:
        raise RuntimeError("bug")

    def damage(runner: Runner) -> Runner:
        steps = dict(runner.steps)
        steps[broken] = replace(steps[broken], run=explode)
        return Runner(runner.engine, steps)

    url = stack.send("CLM010")
    stack.work(damage)
    answer = stack.status(url)
    assert (answer["status"], answer["result"]["decision"]) == ("ready", "query")
    assert set(answer["result"]["fields"]) == FIELDS


def test_nothing_is_kept_if_the_decision_breaks_halfway(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = decision._finish, []

    def fails_once(*args: Any) -> None:
        real(*args)
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the connection was lost")

    monkeypatch.setattr(decision, "_finish", fails_once)
    assert stack.result("CLM010")["decision"] == "partial"
    assert len(calls) == 2
    with Session(stack.engine) as session:
        for table in (AdjudicationRow, BillIndexRow):
            assert session.scalar(select(func.count()).select_from(table)) == 1
        jobs = session.scalars(select(Job).where(Job.step == DECIDE)).one()
        assert jobs.attempts == 2
        assert session.scalar(select(func.count()).select_from(Document)) == len(
            CLAIMS["CLM010"]["doc_types"]
        )


# Attacks


def test_a_page_that_breaks_the_reader_does_not_lose_the_others(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fragile(image: Any) -> Any:
        if image[10, 10].tolist() == [9, 9, 9]:
            raise RuntimeError("the reader broke")
        return read(image)

    monkeypatch.setattr(ocr, "read", fragile)
    evil = stack.pipeline.storage.put(to_png(np.full((20, 30, 3), 9, dtype=np.uint8)))
    url = stack.send("CLM010")
    # The first step only, then one more file as if it had been downloaded too.
    steps = stack.pipeline.steps()
    assert Runner(stack.engine, {DOWNLOAD: steps[DOWNLOAD]}).run_one()
    with Session(stack.engine) as session, session.begin():
        run = session.scalars(select(Run)).one()
        session.add(
            Document(
                run_id=run.id,
                position=99,
                original_name="x.png",
                storage_key=evil,
                sha256=evil,
                mime="image/png",
            )
        )
    stack.work()
    result = stack.status(url)["result"]
    assert (result["decision"], result["payable_amount"]) == ("query", 44145)
    assert "file_unreadable" in stack.codes("CLM010")


def test_all_downloads_together_have_a_limit(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "DOWNLOAD_SECONDS", 0.0)
    url = stack.send("CLM010")
    stack.work()
    assert stack.status(url)["status"] == "failed"
    assert stack.files.hits.total() == 0


@pytest.mark.parametrize(
    "change", [{"claim_id": "a\0b"}, {"policy_number": "\0"}, {"files": ["http://h/\0"]}]
)
def test_a_hidden_character_is_refused(stack: Stack, change: dict[str, Any]) -> None:
    body = {"claim_id": "A", "policy_number": "P", "files": ["http://h/"], "network": True}
    answer = stack.http.post("/api/eval/claims", json=body | change)
    assert answer.status_code == 422
    assert answer.json()["error"]["message"]


def test_a_request_that_is_too_large(stack: Stack) -> None:
    answer = stack.http.post("/api/eval/claims", content=b" " * (2**20 + 1))
    assert answer.status_code == 413
    assert answer.json()["error"]["code"] == "http_413"


def test_a_database_that_is_down_is_said_clearly(stack: Stack) -> None:
    dead = create_engine("postgresql+psycopg://x:x@127.0.0.1:1/x")
    app: Any = stack.http.app
    app.dependency_overrides[get_engine] = lambda: dead
    body = {"claim_id": "A", "policy_number": "P", "files": ["http://h/"], "network": True}
    answer = stack.http.post("/api/eval/claims", json=body)
    assert answer.status_code == 503
    assert "Try again" in answer.json()["error"]["message"]
