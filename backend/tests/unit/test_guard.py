import asyncio
import time
from typing import Any

import pytest
from fastapi import HTTPException, Request
from starlette.types import Message, Receive, Scope, Send

from app.api import guard
from app.api.guard import BodyLimit, SignInLimit, address_of


def ask(
    path: str, pieces: list[bytes], length: str | None = None, cookie: bytes = b""
) -> tuple[int | None, int]:
    """The status that the guard itself answered, and how many pieces were read."""
    read, sent = 0, []

    async def receive() -> Message:
        nonlocal read
        read += 1
        return {"type": "http.request", "body": pieces[read - 1], "more_body": read < len(pieces)}

    async def send(message: Message) -> None:
        sent.append(message)

    async def app(_scope: Scope, receive: Receive, _send: Send) -> None:
        while (await receive())["more_body"]:
            pass

    headers = [(b"cookie", cookie)] + ([(b"content-length", length.encode())] if length else [])
    scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
    try:
        asyncio.run(BodyLimit(app, lambda token: token == "good")(scope, receive, send))
    except HTTPException as exc:
        return exc.status_code, read
    return (sent[0]["status"] if sent else None), read


def test_a_small_request_goes_through() -> None:
    assert ask("/api/eval/claims", [b"{", b"}"], "2") == (None, 2)


@pytest.mark.parametrize("length", [str(guard.MAX_BODY_BYTES + 1), "9" * 5000, "-1", "x"])
def test_a_large_request_is_refused_unread(length: str) -> None:
    assert ask("/api/eval/claims", [b"x"], length) == (413, 0)


def test_a_large_request_without_a_length_is_cut_off() -> None:
    assert ask("/api/auth/login", [b"x" * 2**19] * 100) == (413, 3)


def test_an_upload_needs_a_login_before_it_is_read() -> None:
    large = str(guard.MAX_BODY_BYTES * 5)
    assert ask("/api/claims", [b"x"], large) == (401, 0)
    assert ask("/api/claims", [b"x"], large, b"session=bad") == (401, 0)
    assert ask("/api/claims", [b"x"], large, b"a=1; session=good") == (None, 1)
    too_large = str(guard.MAX_UPLOAD_BYTES + 1)
    assert ask("/api/claims", [b"x"], too_large, b"session=good") == (413, 0)


def test_wrong_passwords_block_one_address_for_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    limit = SignInLimit(wrong=3, seconds=60)
    for _ in range(3):
        limit.check("a")
        limit.failed("a")
    with pytest.raises(HTTPException) as refused:
        limit.check("a")
    assert refused.value.status_code == 429
    limit.check("b")
    now += 61
    limit.check("a")
    limit.failed("b")
    assert list(limit._times) == ["b"]  # old addresses are forgotten


def test_few_passwords_are_checked_at_once() -> None:
    limit = SignInLimit(at_once=1, wait=0.01)
    with limit, pytest.raises(HTTPException) as refused, limit:
        pass
    assert refused.value.status_code == 503
    with limit:
        pass


@pytest.mark.parametrize(
    ("forwarded", "address"),
    [
        (None, "10.0.0.9"),
        ("1.2.3.4", "1.2.3.4"),
        ("9.9.9.9, 1.2.3.4", "1.2.3.4"),  # the first one is what the visitor claims
        ("::ffff:1.2.3.4", "1.2.3.4"),
        ("2001:db8:1:2:3::4", "2001:db8:1:2::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("odd", "odd"),
    ],
)
def test_the_address_is_the_one_our_web_server_saw(forwarded: str | None, address: str) -> None:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    scope: dict[str, Any] = {"type": "http", "headers": headers, "client": ("10.0.0.9", 1)}
    assert address_of(Request(scope)) == address
