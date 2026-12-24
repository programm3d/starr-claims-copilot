"""A stand-in for the core system, on localhost.

GetPolicy replies and faults copy the real ones. The replies of SubmitClaimDecision and
GetClaimStatus are a guess from the published contract: nobody has seen them yet.
"""

import random
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self
from xml.sax.saxutils import escape

NS = "http://starrhealth.example/core/v1"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
USERNAME, PASSWORD = "sandbox", "pass & <word>"
POLICY = {
    "PolicyNumber": "STH2400074",
    "Plan": "SMART",
    "MemberName": "Geeta Menon",
    "Age": "52",
    "Gender": "F",
    "DateOfBirth": "1974-03-09",
    "SumInsured": "500000",
    "FirstPolicyStartDate": "2024-01-20",
}


@dataclass
class Submission:
    claim_id: str
    decision: str
    amount: str
    remarks: str
    request_id: str
    reference: str


@dataclass
class FakeCore:
    latency: float = 0.0
    busy_rate: float = 0.0
    session_calls: int = 25
    session_seconds: float = 300.0
    policies: dict[str, dict[str, str]] = field(
        default_factory=lambda: {"STH2400074": dict(POLICY)}
    )
    script: list[str] = field(default_factory=list)
    """What happens to the next calls: ok, busy, html, drop, lost (processed, then no reply),
    slow (processed, late reply), or a raw "status|body"."""
    script_for: str = ""
    """Apply `script` only to this operation. Empty means to every call."""
    override: dict[str, str] = field(default_factory=dict)
    """Replaces values in GetClaimStatus replies."""

    def __post_init__(self) -> None:
        self.submissions: list[Submission] = []
        self.calls: Counter[str] = Counter()
        self.request_ids: list[str] = []
        self.problems: list[str] = []
        self._sessions: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._random = random.Random(7)  # noqa: S311
        handler = type("Handler", (_Handler,), {"core": self})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> Self:
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(
        self, _t: type[BaseException] | None, _e: BaseException | None, _b: TracebackType | None
    ) -> None:
        self._server.shutdown()
        self._server.server_close()

    def end_sessions(self) -> None:
        with self._lock:
            self._sessions.clear()

    def next_event(self, operation: str) -> str:
        with self._lock:
            self.calls[operation] += 1
            if self.script and self.script_for in ("", operation):
                return self.script.pop(0)
            return "busy" if self._random.random() < self.busy_rate else "ok"

    def handle(self, operation: str, p: dict[str, str]) -> tuple[int, str]:
        with self._lock:
            if operation == "Login":
                if (p.get("Username"), p.get("Password")) != (USERNAME, PASSWORD):
                    return fault("INVALID_REQUEST", 400)
                token = f"token-{self.calls['Login']}"
                self._sessions[token] = [time.monotonic(), 0]
                return reply("Login", {"SessionToken": token})
            session = self._sessions.get(p.get("SessionToken", ""))
            if session is None:
                return fault("SESSION_EXPIRED")
            session[1] += 1
            if session[1] > self.session_calls or (
                time.monotonic() - session[0] > self.session_seconds
            ):
                del self._sessions[p["SessionToken"]]
                return fault("SESSION_EXPIRED")
            if operation == "GetPolicy":
                policy = self.policies.get(p["PolicyNumber"])
                return reply(operation, policy, "Policy") if policy else fault("POLICY_NOT_FOUND")
            if operation == "SubmitClaimDecision":
                return self._submit(p)
            if operation == "GetClaimStatus":
                return self._status(p["ClaimId"])
            return fault("INVALID_REQUEST", 400)

    def _submit(self, p: dict[str, str]) -> tuple[int, str]:
        request_id = p.get("RequestId", "")
        self.request_ids.append(request_id)
        done = next(
            (s for s in self.submissions if request_id and s.request_id == request_id), None
        )
        if done is None:
            reference = f"REF{len(self.submissions) + 1:04}"
            done = Submission(
                p["ClaimId"], p["Decision"], p["PayableAmount"], p["Remarks"], request_id, reference
            )
            self.submissions.append(done)
        return reply(
            "SubmitClaimDecision", {"ReferenceNumber": done.reference, "Status": "ACCEPTED"}
        )

    def _status(self, claim_id: str) -> tuple[int, str]:
        last = next((s for s in reversed(self.submissions) if s.claim_id == claim_id), None)
        if last is None:
            return fault("CLAIM_NOT_FOUND")
        values = {
            "Status": "ACCEPTED",
            "ReferenceNumber": last.reference,
            "PayableAmount": last.amount,
        }
        return reply("GetClaimStatus", values | self.override)


def _wrap(body: str) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<soapenv:Envelope xmlns:soapenv="{SOAP}" '
        f'xmlns:core="{NS}"><soapenv:Body>{body}</soapenv:Body></soapenv:Envelope>'
    )


def reply(operation: str, values: dict[str, str], inside: str = "") -> tuple[int, str]:
    body = "".join(f"<core:{k}>{escape(v)}</core:{k}>" for k, v in values.items())
    if inside:
        body = f"<core:{inside}>{body}</core:{inside}>"
    return 200, _wrap(f"<core:{operation}Response>{body}</core:{operation}Response>")


def fault(code: str, status: int = 500) -> tuple[int, str]:
    return status, _wrap(
        "<soapenv:Fault><faultcode>soapenv:Client</faultcode><faultstring>Refused</faultstring>"
        f"<detail><core:ErrorCode>{code}</core:ErrorCode></detail></soapenv:Fault>"
    )


class _Handler(BaseHTTPRequestHandler):
    core: FakeCore

    def do_POST(self) -> None:
        core = self.core
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        body = ET.fromstring(raw).find(f"{{{SOAP}}}Body")  # noqa: S314
        assert body is not None
        name = body[0].tag.removeprefix(f"{{{NS}}}")
        if self.path != "/core":
            return self._answer(*fault("NOT_FOUND", 404))
        if self.headers["SOAPAction"] != f'"{NS}/{name}"':
            core.problems.append(f"SOAPAction {self.headers['SOAPAction']} for {name}")
        if self.headers["Content-Type"] != "text/xml; charset=utf-8":
            core.problems.append(f"Content-Type {self.headers['Content-Type']}")
        params = {e.tag.removeprefix(f"{{{NS}}}"): e.text or "" for e in body[0]}
        time.sleep(core.latency)
        event = core.next_event(name)
        if event == "busy":
            return self._answer(*fault("SYSTEM_BUSY"))
        if event == "html":
            return self._answer(503, "<html><body>Bad gateway<br></body></html>")
        if event == "drop":
            return self._hang_up()
        if "|" in event:
            status, text = event.split("|", 1)
            return self._answer(int(status), text)
        answer = core.handle(name, params)
        if event == "lost":
            return self._hang_up()
        if event == "slow":
            time.sleep(1.0)
        self._answer(*answer)

    def _hang_up(self) -> None:
        self.close_connection = True

    def _answer(self, status: int, text: str) -> None:
        data = text.encode()
        try:
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", f"{self.core.url}/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the caller stopped waiting

    def do_GET(self) -> None:
        self.core.problems.append(f"GET {self.path}")
        self._answer(200, "")

    def log_message(self, *_: Any) -> None:
        return None
