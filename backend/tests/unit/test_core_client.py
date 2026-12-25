import logging
import threading
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.core_adapter import soap
from app.core_adapter.client import CoreClient
from app.core_adapter.faults import (
    CoreRefused,
    CoreUnavailable,
    PolicyNotFound,
    TemporaryFault,
)
from app.domain.models import Decision
from tests.fake_core import PASSWORD, POLICY, USERNAME, FakeCore

NUMBER = POLICY["PolicyNumber"]
SAMPLES = Path(__file__).parents[3] / "fixtures" / "core_samples"


class Time:
    """A clock that moves only when the client sleeps or a test says so."""

    def __init__(self) -> None:
        self.now, self.slept = 1000.0, list[float]()

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def core() -> Iterator[FakeCore]:
    with FakeCore() as fake:
        yield fake
    assert fake.problems == []


@pytest.fixture
def clock() -> Time:
    return Time()


@pytest.fixture
def client(core: FakeCore, clock: Time) -> CoreClient:
    return make(core, clock)


def make(core: FakeCore, clock: Time, **kwargs: Any) -> CoreClient:
    settings: dict[str, Any] = {"sleep": clock.sleep, "clock": lambda: clock.now} | kwargs
    return CoreClient(core.url, USERNAME, PASSWORD, **settings)


def submit(client: CoreClient, **changes: Any) -> str:
    values: dict[str, Any] = {
        "claim_id": "CLM1", "decision": Decision.PARTIAL, "payable": 4500,
        "remarks": "Policy clauses: 2.1.", "request_id": uuid4(),
    }  # fmt: skip
    return client.submit_decision(**values | changes)


# Replies


def test_policy(client: CoreClient) -> None:
    policy = client.get_policy(NUMBER)
    assert (policy.plan_code, policy.age, policy.member_name) == ("SMART", 52, "Geeta Menon")
    assert policy.sum_insured == Decimal(500000)
    assert (policy.date_of_birth, policy.first_start) == (date(1974, 3, 9), date(2024, 1, 20))


@pytest.mark.parametrize("path", sorted(SAMPLES.glob("*.xml")), ids=lambda p: p.stem)
def test_real_replies_are_read(core: FakeCore, client: CoreClient, path: Path) -> None:
    core.script_for, core.script = "GetPolicy", [f"200|{path.read_text('utf-8')}"]
    number = path.stem.removeprefix("GetPolicy_")
    assert client.get_policy(number).number == number


def test_special_characters_survive_both_ways(core: FakeCore, client: CoreClient) -> None:
    core.policies[NUMBER]["MemberName"] = "Rao & Sons <वी>"
    assert client.get_policy(NUMBER).member_name == "Rao & Sons <वी>"
    submit(client, remarks='a & b < c > "d" \x00\x0b</v1:Remarks>')
    assert core.submissions[0].remarks == 'a & b < c > "d" </v1:Remarks>'


def test_submission_and_status(core: FakeCore, client: CoreClient) -> None:
    assert submit(client, decision=Decision.QUERY) == "REF0001"
    assert (core.submissions[0].decision, core.submissions[0].amount) == ("QUERY", "4500")
    status = client.claim_status("CLM1")
    assert (status.reference_number, status.payable) == ("REF0001", Decimal(4500))
    core.override = {"PayableAmount": ""}
    assert client.claim_status("CLM1").payable is None


@pytest.mark.parametrize(
    "change",
    [
        {"SumInsured": "lots"}, {"SumInsured": "-5"}, {"SumInsured": "NaN"}, {"Age": ""},
        {"DateOfBirth": "09/03/1974"}, {"PolicyNumber": "STH2400111"},
    ],
)  # fmt: skip
def test_a_policy_that_makes_no_sense_is_refused(
    core: FakeCore, client: CoreClient, change: dict[str, str]
) -> None:
    core.policies[NUMBER] |= change
    with pytest.raises(CoreRefused, match="UNEXPECTED_REPLY"):
        client.get_policy(NUMBER)
    assert core.calls["GetPolicy"] == 1


def test_missing_reference_number_is_not_a_success(core: FakeCore, client: CoreClient) -> None:
    empty = '<e:Envelope xmlns:e="x"><e:Body><ok/></e:Body></e:Envelope>'
    core.script_for, core.script = "SubmitClaimDecision", [f"200|{empty}"]
    with pytest.raises(CoreRefused, match="reference"):
        submit(client)


# Faults


@pytest.mark.parametrize("event", ["busy", "html", "drop", "200|", "200|<html></html>", "429|x"])
def test_temporary_faults_are_repeated(core: FakeCore, client: CoreClient, event: str) -> None:
    core.script_for, core.script = "GetPolicy", [event, event]
    assert client.get_policy(NUMBER).age == 52
    assert core.calls == {"Login": 1, "GetPolicy": 3}


def test_backs_off_then_gives_up(core: FakeCore, client: CoreClient, clock: Time) -> None:
    core.script_for, core.script = "GetPolicy", ["busy"] * 20
    with pytest.raises(CoreUnavailable, match="SYSTEM_BUSY"):
        client.get_policy(NUMBER)
    assert core.calls["GetPolicy"] == 8
    for slept, nominal in zip(clock.slept, [0.5, 1, 2, 4, 8, 8, 8], strict=True):
        assert 0.75 * nominal <= slept <= 1.25 * nominal


def test_failing_login_is_not_multiplied_by_the_calls_own_retries(
    core: FakeCore, client: CoreClient
) -> None:
    core.script_for, core.script = "Login", ["busy"] * 100
    with pytest.raises(CoreUnavailable):
        client.get_policy(NUMBER)
    assert core.calls == {"Login": 8}


def test_time_limit(core: FakeCore, client: CoreClient, clock: Time) -> None:
    core.busy_rate = 1.0
    with pytest.raises(CoreUnavailable):
        client.get_policy(NUMBER, within=6)
    assert clock.now <= 1006
    with pytest.raises(CoreUnavailable, match="OUT_OF_TIME"):
        client.get_policy(NUMBER, within=0)


def test_unknown_policy_and_our_own_mistakes_are_not_repeated(
    core: FakeCore, client: CoreClient, clock: Time, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(PolicyNotFound):
        client.get_policy("STH0")
    core.script_for, core.script = "GetPolicy", ["400|x"]
    with pytest.raises(CoreRefused, match="HTTP_400"):
        client.get_policy(NUMBER)
    assert (core.calls["GetPolicy"], clock.slept) == (2, [])
    assert [r.levelno for r in caplog.records] == [logging.ERROR] * 2


@pytest.mark.parametrize("code", ["INVALID_REQUEST", "NOT_FOUND"])
def test_our_mistakes_are_not_repeated_even_with_status_500(code: str) -> None:
    body = f"<Envelope><Fault><ErrorCode>{code}</ErrorCode></Fault></Envelope>".encode()
    with pytest.raises(CoreRefused, match=code):
        soap.read_reply(500, body)


def test_wrong_path_is_a_configuration_error(core: FakeCore) -> None:
    client = CoreClient(core.url + "/old", USERNAME, PASSWORD)
    with pytest.raises(CoreRefused, match="NOT_FOUND"):
        client.get_policy(NUMBER)
    with pytest.raises(ValueError, match="CORE_BASE_URL"):
        CoreClient("file:///etc", USERNAME, PASSWORD)


@pytest.mark.parametrize("status", [301, 302, 303, 307])
def test_redirects_are_not_followed(core: FakeCore, client: CoreClient, status: int) -> None:
    core.script = [f"{status}|"]
    with pytest.raises(CoreRefused, match=f"HTTP_{status}"):
        client.get_policy(NUMBER)
    assert core.calls == {"Login": 1}


def test_document_types_are_refused() -> None:
    bomb = b'<!DOCTYPE x [<!ENTITY a "ha">]><Envelope><Status>&a;</Status></Envelope>'
    with pytest.raises(TemporaryFault, match="UNREADABLE"):
        soap.read_reply(200, bomb)


def test_a_fault_sent_with_status_200_is_still_a_fault() -> None:
    body = b"<Envelope><Fault><ErrorCode>POLICY_NOT_FOUND</ErrorCode></Fault></Envelope>"
    with pytest.raises(PolicyNotFound):
        soap.read_reply(200, body)


# Sessions


def test_expiry_is_invisible(core: FakeCore, client: CoreClient, clock: Time) -> None:
    for _ in range(3):
        client.get_policy(NUMBER)
        core.end_sessions()
    request = uuid4()
    submit(client, request_id=request)
    assert core.request_ids == [str(request)]
    assert core.calls["Login"] == 4
    assert clock.slept == []


def test_session_that_never_works_ends_with_an_error(core: FakeCore, client: CoreClient) -> None:
    core.session_calls = 0
    with pytest.raises(CoreUnavailable, match="SESSION_EXPIRED"):
        client.get_policy(NUMBER)
    assert core.calls["GetPolicy"] <= 9


def test_renewed_before_either_limit(core: FakeCore, client: CoreClient, clock: Time) -> None:
    for _ in range(50):
        client.get_policy(NUMBER)
    assert core.calls == {"Login": 3, "GetPolicy": 50}  # 22 calls each, and none was refused
    clock.now += 239
    client.get_policy(NUMBER)
    assert core.calls["Login"] == 3
    clock.now += 2
    client.get_policy(NUMBER)
    assert core.calls == {"Login": 4, "GetPolicy": 52}


def test_threads_share_one_login(core: FakeCore, client: CoreClient) -> None:
    core.latency = 0.05
    in_parallel(16, lambda: client.get_policy(NUMBER))
    assert core.calls == {"Login": 1, "GetPolicy": 16}


def test_many_threads_with_a_busy_core_that_drops_sessions(
    core: FakeCore, clock: Time, monkeypatch: pytest.MonkeyPatch
) -> None:
    # About 4 in 10 calls fail here, so with 8 tries one in 20 runs would fail by chance.
    monkeypatch.setattr("app.core_adapter.client.TRIES", 30)
    core.busy_rate, core.session_calls = 0.25, 9
    client = make(core, clock)
    in_parallel(8, lambda: [client.get_policy(NUMBER) for _ in range(10)])


def in_parallel(count: int, work: Any) -> None:
    errors: list[Exception] = []

    def run() -> None:
        try:
            work()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_half_of_all_calls_busy(core: FakeCore, client: CoreClient) -> None:
    core.busy_rate = 0.5
    for i in range(40):
        submit(client, claim_id=f"C{i}")
    assert [s.claim_id for s in core.submissions] == [f"C{i}" for i in range(40)]


# Submitting once


@pytest.mark.parametrize("event", ["lost", "slow"])
def test_processed_but_no_answer(core: FakeCore, clock: Time, event: str) -> None:
    core.script_for, core.script = "SubmitClaimDecision", [event]
    client = make(core, clock, timeout=0.3)
    assert submit(client) == "REF0001"
    assert (len(core.submissions), len(core.request_ids)) == (1, 2)


def test_nothing_secret_is_logged(
    core: FakeCore, client: CoreClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    core.busy_rate = 1.0
    with pytest.raises(CoreUnavailable):
        client.get_policy(NUMBER)
    core.busy_rate = 0
    with pytest.raises(PolicyNotFound) as caught:
        client.get_policy("STH0")
    text = caplog.text + repr(caught.getrepr(chain=True)) + repr(client)
    assert caplog.records
    assert not any(secret in text for secret in ("token-", PASSWORD))
