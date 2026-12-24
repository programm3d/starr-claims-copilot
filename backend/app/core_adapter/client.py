"""The four core operations, with a shared session, retries and checked replies.

One client per process: its threads share one login. Safe to use from many threads.
"""

import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from uuid import UUID

from app.core_adapter import soap
from app.core_adapter.faults import CoreRefused, CoreUnavailable, SessionExpired, TemporaryFault
from app.domain.models import Decision
from app.settings import get_settings

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15.0
TRIES = 8
FIRST_DELAY, LONGEST_DELAY = 0.5, 8.0
# The core ends a session after 5 minutes or 25 calls. Renew before either.
SESSION_SECONDS, SESSION_CALLS = 240.0, 22


@dataclass(frozen=True)
class CorePolicy:
    number: str
    plan_code: str
    member_name: str
    age: int
    date_of_birth: date
    sum_insured: Decimal
    first_start: date


@dataclass(frozen=True)
class CoreClaimStatus:
    status: str
    reference_number: str
    payable: Decimal | None
    """None when the core gives no amount."""


class CoreClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("CORE_BASE_URL must start with https:// or http://")
        self._url = base_url.rstrip("/")
        self._login = {"Username": username, "Password": password}
        self._timeout, self._sleep, self._clock = timeout, sleep, clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._since, self._calls = 0.0, 0

    # Operations

    def get_policy(self, number: str, *, within: float | None = None) -> CorePolicy:
        """`within` limits the seconds spent, retries included."""
        reply = self._call("GetPolicy", {"PolicyNumber": number}, within)
        try:
            policy = CorePolicy(
                number=reply["PolicyNumber"],
                plan_code=reply["Plan"],
                member_name=reply["MemberName"],
                age=int(reply["Age"]),
                date_of_birth=date.fromisoformat(reply["DateOfBirth"]),
                sum_insured=_money(reply["SumInsured"]),
                first_start=date.fromisoformat(reply["FirstPolicyStartDate"]),
            )
        except (KeyError, ValueError) as exc:
            raise CoreRefused(f"UNEXPECTED_REPLY: GetPolicy, {type(exc).__name__}") from None
        if policy.number != number:
            raise CoreRefused("UNEXPECTED_REPLY: GetPolicy returned another policy")
        return policy

    def submit_decision(
        self, *, claim_id: str, decision: Decision, payable: int, remarks: str, request_id: UUID
    ) -> str:
        """The core's reference number. Repeating a request_id does not submit twice."""
        params = {
            "ClaimId": claim_id,
            "Decision": decision.value.upper(),
            "PayableAmount": str(payable),
            "Remarks": remarks,
            "RequestId": str(request_id),
        }
        reference = self._call("SubmitClaimDecision", params).get("ReferenceNumber")
        if not reference:
            raise CoreRefused("UNEXPECTED_REPLY: SubmitClaimDecision gave no reference number")
        return reference

    def claim_status(self, claim_id: str) -> CoreClaimStatus:
        reply = self._call("GetClaimStatus", {"ClaimId": claim_id})
        amount = reply.get("PayableAmount")
        try:
            payable = _money(amount) if amount else None
        except ValueError:
            raise CoreRefused("UNEXPECTED_REPLY: GetClaimStatus, bad amount") from None
        return CoreClaimStatus(reply.get("Status", ""), reply.get("ReferenceNumber", ""), payable)

    # Session and retries

    def _call(
        self, operation: str, params: dict[str, str], within: float | None = None
    ) -> dict[str, str]:
        give_up_at = None if within is None else self._clock() + within

        def attempt() -> dict[str, str]:
            token = self._session(give_up_at)
            try:
                return self._send(operation, {"SessionToken": token} | params, give_up_at)
            except SessionExpired:
                self._forget(token)
                raise

        return self._retry(operation, attempt, give_up_at)

    def _session(self, give_up_at: float | None) -> str:
        """The shared token. Threads wait here while one of them logs in."""
        left = -1 if give_up_at is None else max(0.0, give_up_at - self._clock())
        if not self._lock.acquire(timeout=left):
            raise CoreUnavailable("OUT_OF_TIME waiting for a login")
        try:
            old = self._clock() - self._since >= SESSION_SECONDS or self._calls >= SESSION_CALLS
            if self._token is None or old:
                self._token = None
                started = self._clock()
                reply = self._retry(
                    "Login", lambda: self._send("Login", self._login, give_up_at), give_up_at
                )
                token = reply.get("SessionToken")
                if not token:
                    raise CoreRefused("UNEXPECTED_REPLY: Login gave no token")
                self._token, self._since, self._calls = token, started, 0
            self._calls += 1
            return self._token
        finally:
            self._lock.release()

    def _forget(self, token: str) -> None:
        with self._lock:
            if self._token == token:  # another thread may have logged in already
                self._token = None

    def _send(
        self, operation: str, params: dict[str, str], give_up_at: float | None
    ) -> dict[str, str]:
        timeout = self._timeout
        if give_up_at is not None:
            timeout = min(timeout, give_up_at - self._clock())
            if timeout <= 0:
                raise CoreUnavailable("OUT_OF_TIME")
        try:
            return soap.send(self._url, operation, params, timeout)
        except CoreRefused as exc:
            log.error("core refused %s: %s", operation, exc)
            raise

    def _retry(
        self, operation: str, attempt: Callable[[], dict[str, str]], give_up_at: float | None
    ) -> dict[str, str]:
        failures, renewed = 0, False
        while True:
            try:
                return attempt()
            except TemporaryFault as exc:
                if isinstance(exc, SessionExpired) and not renewed:
                    renewed = True  # normal: log in again and repeat at once
                    continue
                failures += 1
                spread = random.uniform(0.75, 1.25)  # noqa: S311
                delay = min(LONGEST_DELAY, FIRST_DELAY * 2 ** (failures - 1)) * spread
                late = give_up_at is not None and self._clock() + delay >= give_up_at
                if failures >= TRIES or late:
                    log.warning("core %s: gave up after %s tries: %s", operation, failures, exc)
                    raise CoreUnavailable(str(exc)) from None
            self._sleep(delay)


def _money(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("not an amount") from None
    if not value.is_finite() or value < 0:
        raise ValueError("not an amount")
    return value


@lru_cache
def get_client() -> CoreClient | None:
    """This process's client. None when CORE_BASE_URL is empty."""
    s = get_settings()
    return (
        CoreClient(s.core_base_url, s.core_username, s.core_password) if s.core_base_url else None
    )
