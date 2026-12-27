"""The officer's API, on claims that went through the real pipeline."""

import threading
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.claims import storage
from app.db.models import AuditEvent, Claim, ClaimStatus, Role, Run
from app.storage import Storage
from app.users import make_token, read_token, set_password, sign_in
from tests.claims import CLAIMS
from tests.file_server import picture
from tests.integration.test_pipeline import FLAGGED, Stack, stack

__all__ = ["stack"]  # the fixture
JSON = dict[str, Any]


@pytest.fixture
def officer(stack: Stack) -> Iterator[TestClient]:
    yield login(stack, "asha")


def login(stack: Stack, name: str, role: Role = Role.OFFICER) -> TestClient:
    app: Any = stack.http.app
    app.dependency_overrides[storage] = lambda: stack.pipeline.storage
    with Session(stack.engine) as session, session.begin():
        password = set_password(session, name, name.title(), role)
    client = TestClient(app, base_url="https://claims.example")
    answer = client.post("/api/auth/login", json={"username": name, "password": password})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "username": name, "display_name": name.title(), "role": role.value
    }  # fmt: skip
    return client


def queue(client: TestClient, **params: Any) -> list[JSON]:
    answer = client.get("/api/claims", params=params)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["total"] >= len(body["claims"])
    return list(body["claims"])


def names(claims: list[JSON]) -> list[str]:
    return [claim["claim_id"] for claim in claims]


def case(client: TestClient, claim_id: str) -> JSON:
    found = queue(client, q=claim_id, include_decided=True)
    answer = client.get(f"/api/claims/{found[0]['id']}")
    assert answer.status_code == 200, answer.text
    body: JSON = answer.json()
    return body


# Signing in


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/me"),
        ("GET", "/api/claims"),
        ("POST", "/api/claims"),
        ("POST", "/api/claims/next"),
        ("GET", f"/api/claims/{'0' * 32}"),
        ("POST", f"/api/claims/{'0' * 32}/claim"),
        ("DELETE", f"/api/claims/{'0' * 32}/claim"),
        ("POST", f"/api/claims/{'0' * 32}/reprocess"),
        ("PUT", f"/api/claims/{'0' * 32}/network"),
        ("POST", f"/api/claims/{'0' * 32}/decision"),
        ("POST", f"/api/claims/{'0' * 32}/core/retry"),
        ("GET", f"/api/claims/{'0' * 32}/audit"),
        ("GET", "/api/metrics"),
        ("GET", "/api/overrides"),
        ("GET", f"/api/pages/{'0' * 32}/image"),
    ],
)
def test_nothing_without_signing_in(stack: Stack, method: str, path: str) -> None:
    for cookies in ({}, {"session": "x"}, {"session": f"{'0' * 32}.99999999999.é"}):
        stack.http.cookies.clear()
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()}
        assert stack.http.request(method, path, headers=headers).status_code == 401


def test_wrong_password(stack: Stack, officer: TestClient) -> None:
    for name in ("asha", "nobody"):
        answer = stack.http.post("/api/auth/login", json={"username": name, "password": "wrong"})
        assert answer.status_code == 401
        assert "set-cookie" not in answer.headers


def test_sign_out_and_cookie_flags(stack: Stack) -> None:
    client = login(stack, "asha")
    with Session(stack.engine) as session, session.begin():
        password = set_password(session, "asha", "Asha", Role.OFFICER)
    assert client.get("/api/me").status_code == 401  # a new password ends old sessions
    answer = client.post("/api/auth/login", json={"username": "asha", "password": password})
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" in cookie
    assert client.get("/api/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/me").status_code == 401


def test_a_token_ends_and_cannot_be_changed(stack: Stack) -> None:
    with Session(stack.engine) as session, session.begin():
        password = set_password(session, "asha", "Asha", Role.OFFICER)
        user = sign_in(session, "asha", password)
        assert user
        good = make_token(user, "secret")
        assert read_token(session, good, "secret") is user
        assert read_token(session, good, "other") is None
        assert read_token(session, make_token(user, "secret", now=1000), "secret") is None
        user_id, expires, signature = good.split(".")
        assert read_token(session, f"{user_id}.{int(expires) + 1}.{signature}", "secret") is None


# The queue


def test_queue_order_and_filters(stack: Stack, officer: TestClient) -> None:
    assert queue(officer) == []
    for claim_id in ("CLM010", "CLM004", "CLM032", "CLM008"):
        stack.send(claim_id)
    waiting = queue(officer)
    assert names(waiting) == ["CLM010", "CLM004", "CLM032", "CLM008"]
    assert {(c["status"], c["recommendation"]) for c in waiting} == {("queued", None)}
    stack.work()
    first = queue(officer)[0]
    assert first["recommendation"] == {
        "decision": "partial", "billed": "68100.00", "payable": "44145", "flags": [],
        "claim_type": "inpatient",
    }  # fmt: skip
    assert first["patient"] == CLAIMS["CLM010"]["bill"]["patient"]
    assert first["plan"]
    assert names(queue(officer, flagged=True)) == ["CLM032", "CLM008"]
    assert names(queue(officer, flagged=False)) == ["CLM010", "CLM004"]
    assert names(queue(officer, decision="partial")) == ["CLM010"]
    assert names(queue(officer, q="clm00")) == ["CLM004", "CLM008"]
    assert names(queue(officer, q=first["patient"][:6].upper())) == ["CLM010"]
    assert queue(officer, q="%") == []
    assert queue(officer, source="upload") == []
    assert queue(officer, mine=True) == []
    with Session(stack.engine) as session, session.begin():
        done = update(Claim).where(Claim.external_id == "CLM010")
        session.execute(done.values(status=ClaimStatus.DECIDED))
    assert "CLM010" not in names(queue(officer))
    assert names(queue(officer, status="decided")) == ["CLM010"]
    assert "CLM010" in names(queue(officer, include_decided=True))


def test_next_claim_goes_to_one_officer(stack: Stack, officer: TestClient) -> None:
    other = login(stack, "ravi")
    ids = ["CLM010", "CLM001", "CLM004", "CLM005"]
    for claim_id in ids:
        stack.send(claim_id)
    assert officer.post("/api/claims/next").json() == {"id": None}
    stack.work()
    taken: list[str] = []
    threads = [
        threading.Thread(target=lambda c=c: taken.append(c.post("/api/claims/next").json()["id"]))
        for c in (officer, other, officer, other)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(taken)) == 4
    assert None not in taken
    assert len(queue(officer, mine=True)) == len(queue(other, mine=True)) == 2
    assert officer.post("/api/claims/next").json() == {"id": None}


def test_take_and_put_back(stack: Stack, officer: TestClient) -> None:
    other, admin = login(stack, "ravi"), login(stack, "boss", Role.ADMIN)
    stack.result("CLM010")
    path = f"/api/claims/{queue(officer)[0]['id']}/claim"
    assert officer.post(path).status_code == 204
    assert officer.post(path).status_code == 204
    assert other.post(path).status_code == 409
    assert other.delete(path).status_code == 403
    assert (case(officer, "CLM010")["mine"], case(other, "CLM010")["mine"]) == (True, False)
    assert case(other, "CLM010")["assigned_to"] == "Asha"
    assert admin.delete(path).status_code == 204
    assert other.post(path).status_code == 204
    with Session(stack.engine) as session:
        query = select(AuditEvent.action).where(AuditEvent.actor != "system")
        actions = list(session.scalars(query.order_by(AuditEvent.id)))
    assert [a for a in actions if a != "claim.viewed"] == [
        "claim.taken", "claim.released", "claim.taken"
    ]  # fmt: skip
    assert actions.count("claim.viewed") == 2  # once for each officer who looked


# One claim


def test_every_pack_claim_adds_up_and_shows_its_source(stack: Stack, officer: TestClient) -> None:
    for claim_id in sorted(CLAIMS):
        stack.send(claim_id)
    stack.work()
    for claim_id in sorted(CLAIMS):
        found = case(officer, claim_id)
        pages = {page["id"]: page for page in found["pages"]}
        assert len(pages) == len(CLAIMS[claim_id]["doc_types"])
        made = found["recommendation"]
        total = Decimal(made["billed"])
        for step in made["steps"]:
            total += Decimal(step["change"])
            assert Decimal(step["total"]) == total
            assert step["label"] != "Not worked out"
            assert step["reason"]
        assert total == Decimal(made["payable"]), claim_id
        cited = {n for row in [*made["lines"], *made["steps"]] for n in row["clauses"]}
        assert cited <= set(made["clauses"])
        assert all(made["clauses"].values())
        chosen = [f for f in found["fields"] if f["chosen"] and f["method"] != "derived"]
        for place in [*made["lines"], *chosen]:
            assert place["page_id"] in pages, (claim_id, place)
            left, top, right, bottom = place["box"]
            assert 0 <= left < right
            assert 0 <= top < bottom
        flags = [f["code"] for f in found["findings"] if f["severity"] == "flag"]
        assert flags == FLAGGED.get(claim_id, [])
        if flags:
            assert "7.4" in made["clauses"]


def test_a_duplicate_links_to_the_first_claim(stack: Stack, officer: TestClient) -> None:
    stack.send("CLM004")
    stack.result("CLM032")
    first = case(officer, "CLM004")
    finding = case(officer, "CLM032")["findings"][0]
    assert finding["other_claim"] == {"claim_id": "CLM004", "id": first["id"]}


def test_a_bad_file_is_told_once(stack: Stack, officer: TestClient) -> None:
    files = [*stack.files.urls("CLM010"), f"{stack.files.url}/missing/CLM010/x.pdf"]
    stack.result("CLM010", files)
    codes = [f["code"] for f in case(officer, "CLM010")["findings"]]
    assert codes.count("file_unreachable") == 1


def test_a_claim_nobody_could_work_out_still_opens(stack: Stack, officer: TestClient) -> None:
    stack.core.policies = {}
    files = [u for u in stack.files.urls("CLM010") if CLAIMS["CLM010"]["doc_types"][
        u.rsplit("/", 1)[1]] != "id"]  # fmt: skip
    stack.result("CLM010", files)
    made = case(officer, "CLM010")["recommendation"]
    assert (made["decision"], made["payable"], made["clauses"]) == ("query", "0", {})
    assert made["steps"][-1]["total"] == "0.00"


def test_a_claim_in_progress_and_a_failed_one(stack: Stack, officer: TestClient) -> None:
    stack.send("CLM010", [f"{stack.files.url}/missing/CLM010/x.pdf"])
    waiting = case(officer, "CLM010")
    assert (waiting["status"], waiting["recommendation"], waiting["pages"]) == ("queued", None, [])
    path = f"/api/claims/{waiting['id']}/reprocess"
    assert officer.post(path).status_code == 409
    stack.work()
    failed = case(officer, "CLM010")
    assert (failed["status"], failed["run"]["status"]) == ("failed", "failed")
    assert failed["run"]["error"]
    assert officer.post(path).status_code == 204
    assert case(officer, "CLM010")["status"] == "queued"


def test_page_image(stack: Stack, officer: TestClient) -> None:
    stack.result("CLM010")
    page = case(officer, "CLM010")["pages"][0]["id"]
    answer = officer.get(f"/api/pages/{page}/image")
    assert answer.content.startswith(b"\xff\xd8\xff")
    assert answer.headers["content-type"] == "image/jpeg"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert officer.get(f"/api/pages/{'0' * 32}/image").status_code == 404
    assert officer.get(f"/api/claims/{'0' * 32}").status_code == 404


# Processing again, and uploads


def test_processing_again_uses_the_stored_files(stack: Stack, officer: TestClient) -> None:
    url = stack.send("CLM010")
    stack.work()
    before, hits = stack.status(url), stack.files.hits.total()
    path = f"/api/claims/{queue(officer)[0]['id']}/reprocess"
    assert officer.post(path).status_code == 204
    assert officer.post(path).status_code == 409
    stack.work()
    found = case(officer, "CLM010")
    assert (found["run"]["number"], found["status"]) == (2, "ready")
    assert found["recommendation"]["payable"] == "44145"
    assert stack.files.hits.total() == hits
    assert stack.status(url) == before  # the graders' link keeps its own result
    other = login(stack, "ravi")
    assert other.post(path.replace("reprocess", "claim")).status_code == 204
    assert officer.post(path).status_code == 409


def test_a_decided_claim_is_left_alone(stack: Stack, officer: TestClient) -> None:
    stack.result("CLM010")
    with Session(stack.engine) as session, session.begin():
        session.execute(update(Claim).values(status=ClaimStatus.DECIDED))
    claim = queue(officer, status="decided")[0]["id"]
    assert officer.post(f"/api/claims/{claim}/reprocess").status_code == 409
    assert officer.post(f"/api/claims/{claim}/claim").status_code == 409


def send_files(client: TestClient, files: list[tuple[str, bytes]], policy: str) -> Any:
    parts = [("files", (name, data)) for name, data in files]
    return client.post("/api/claims", data={"policy_number": policy}, files=parts)


def test_upload(stack: Stack, officer: TestClient) -> None:
    files = [(name, picture(f"CLM010/{name}")) for name in CLAIMS["CLM010"]["doc_types"]]
    answer = send_files(officer, files, f" {CLAIMS['CLM010']['policy_number'].lower()} ")
    assert answer.status_code == 201, answer.text
    stack.work()
    found = queue(officer, source="upload")[0]
    assert (found["id"], found["status"]) == (answer.json()["id"], "ready")
    assert found["recommendation"]["payable"] == "44145"
    with Session(stack.engine) as session:
        received = select(AuditEvent.actor).where(AuditEvent.action == "claim.received")
        assert session.scalars(received).one().startswith("user:")


def test_a_file_that_cannot_be_used_is_named(stack: Stack, officer: TestClient) -> None:
    answer = send_files(officer, [("notes.txt", b"hello")], "STH1")
    assert answer.status_code == 422
    assert "notes.txt" in answer.json()["error"]["message"]
    assert send_files(officer, [], "STH1").status_code == 422
    many = [("a.txt", b"x")] * 41
    assert "40" in send_files(officer, many, "STH1").json()["error"]["message"]
    with Session(stack.engine) as session:
        assert session.scalar(select(func.count()).select_from(Run)) == 0


# Attacks


def test_the_test_hook_cannot_change_an_officers_claim(stack: Stack, officer: TestClient) -> None:
    files = [(name, picture(f"CLM010/{name}")) for name in CLAIMS["CLM010"]["doc_types"]]
    assert send_files(officer, files, CLAIMS["CLM010"]["policy_number"]).status_code == 201
    stack.work()
    before = queue(officer)
    body = {"claim_id": names(before)[0], "policy_number": "EVIL", "files": ["http://h/a"]}
    answer = stack.http.post("/api/eval/claims", json=body)
    assert answer.status_code == 409, answer.text
    assert queue(officer) == before


def test_guessing_passwords_is_stopped(stack: Stack, officer: TestClient) -> None:
    guess = {"username": "asha", "password": "wrong"}
    evil = {"X-Forwarded-For": "asha, 6.6.6.6"}
    answers = [stack.http.post("/api/auth/login", json=guess, headers=evil) for _ in range(21)]
    assert [a.status_code for a in answers] == [401] * 20 + [429]
    assert "minutes" in answers[-1].json()["error"]["message"]
    # Nobody else is locked out, not even from the same account.
    assert stack.http.post("/api/auth/login", json=guess).status_code == 401
    assert officer.get("/api/me").status_code == 200


def test_hidden_characters_from_an_officer(stack: Stack, officer: TestClient) -> None:
    page = picture("CLM010/" + next(iter(CLAIMS["CLM010"]["doc_types"])))
    assert officer.get("/api/claims", params={"q": "\0"}).status_code == 422
    assert send_files(officer, [("a.png", page)], "A\0B").status_code == 422
    login_try = {"username": "a\0", "password": "x"}
    assert stack.http.post("/api/auth/login", json=login_try).status_code == 422


def test_a_page_whose_image_is_gone(stack: Stack, officer: TestClient, tmp_path: Path) -> None:
    stack.result("CLM010")
    page = case(officer, "CLM010")["pages"][0]["id"]
    app: Any = stack.http.app
    app.dependency_overrides[storage] = lambda: Storage(tmp_path / "empty")
    answer = officer.get(f"/api/pages/{page}/image")
    assert answer.status_code == 404
    assert answer.json()["error"]["message"]
