"""Stops requests that are too large, and too many wrong passwords."""

import threading
import time
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.extraction.files import MAX_FILE_BYTES

MAX_FILES = 40
MAX_BODY_BYTES = 2**20
MAX_UPLOAD_BYTES = MAX_FILES * MAX_FILE_BYTES + MAX_BODY_BYTES
UPLOAD = ("POST", "/api/claims")


class BodyLimit:
    """Runs before the body is read: otherwise anyone could fill our memory or our disk."""

    def __init__(self, app: ASGIApp, signed_in: Callable[[str], bool]) -> None:
        self.app, self.signed_in = app, signed_in

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {name: value.decode("latin-1") for name, value in scope["headers"]}
        limit = MAX_BODY_BYTES
        if (scope["method"], scope["path"]) == UPLOAD:
            if not await run_in_threadpool(self.signed_in, _session(headers.get(b"cookie", ""))):
                await _refuse(401, "Sign in to continue.")(scope, receive, send)
                return
            limit = MAX_UPLOAD_BYTES
        too_large = f"The request is larger than {limit // 2**20} MB."
        length = headers.get(b"content-length", "0")
        if not length.isdecimal() or int(length[:20]) > limit:
            await _refuse(413, too_large)(scope, receive, send)
            return
        size = 0

        async def counted() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > limit:  # sent in pieces, without saying how much
                raise HTTPException(413, too_large)
            return message

        await self.app(scope, counted, send)


def _session(cookies: str) -> str:
    try:
        found = SimpleCookie(cookies).get("session")
    except CookieError:
        return ""
    return found.value if found else ""


def _refuse(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": f"http_{status}", "message": message}},
        status_code=status,
        headers={"Connection": "close"},
    )


class SignInLimit:
    """Counts wrong passwords by address, not by name: otherwise anyone could lock an officer out.

    Kept in memory: there is one API process, and a restart may forget.
    """

    def __init__(
        self, wrong: int = 20, seconds: float = 300, at_once: int = 4, wait: float = 5
    ) -> None:
        self.wrong, self.seconds, self.wait = wrong, seconds, wait
        self._times: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._checks = threading.BoundedSemaphore(at_once)
        """Each check takes 16 MB and a tenth of a second of a core, on purpose."""

    def __enter__(self) -> None:
        if not self._checks.acquire(timeout=self.wait):
            raise HTTPException(503, "Too many people are signing in. Try again in a minute.")

    def __exit__(self, *_: object) -> None:
        self._checks.release()

    def check(self, address: str) -> None:
        with self._lock:
            if len(self._recent(address)) >= self.wrong:
                raise HTTPException(
                    429, "Too many wrong passwords. Try again in a few minutes.",
                    headers={"Retry-After": str(int(self.seconds))},
                )  # fmt: skip

    def failed(self, address: str) -> None:
        with self._lock:
            for other in list(self._times):
                if not self._recent(other):
                    del self._times[other]
            self._times.setdefault(address, []).append(time.monotonic())

    def _recent(self, address: str) -> list[float]:
        since = time.monotonic() - self.seconds
        recent = [t for t in self._times.get(address, []) if t > since]
        if address in self._times:
            self._times[address] = recent
        return recent


def address_of(request: Request) -> str:
    """The last address in the header is the one that our own web server saw and wrote."""
    forwarded = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
    text = forwarded or (request.client.host if request.client else "")
    try:
        address = ip_address(text)
    except ValueError:
        return text
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # One customer has a whole /64.
        return str(ip_network((int(address), 64), strict=False))
    return str(address)
