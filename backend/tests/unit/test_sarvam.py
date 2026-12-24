"""Against a small server on this computer. Nothing here reaches the real service."""

import base64
import json
import threading
from collections.abc import Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from app.extraction.vision import schema
from app.llm import sarvam
from app.llm.base import LabelledImage, LlmError, Reply, ResidencyError
from app.llm.create import create_llm
from app.settings import Settings

KEY = "test-key"


class Service(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.replies: list[tuple[int, bytes]] = []
        self.calls: list[tuple[dict[str, str], dict[str, Any]]] = []


class Handler(BaseHTTPRequestHandler):
    server: Service

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        headers = {name.lower(): value for name, value in self.headers.items()}
        self.server.calls.append((headers, body))
        status, reply = self.server.replies.pop(0)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[Service]:
    with Service() as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        monkeypatch.setattr(sarvam, "URL", f"http://127.0.0.1:{server.server_port}/chat")
        monkeypatch.setattr(sarvam, "RETRY_AFTER_SECONDS", 0)
        yield server
        server.shutdown()
        thread.join()


def settings(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_provider": "sarvam",
        "llm_model": "gemma4",
        "sarvam_api_key": KEY,
    }
    return Settings(**(values | changes))


def answer(text: str | None = '{"pages": []}', stop: str = "stop") -> tuple[int, bytes]:
    message = {"role": "assistant", "content": text, "reasoning_content": "hm"}
    reply = {
        "choices": [{"index": 0, "finish_reason": stop, "message": message}],
        "usage": {"prompt_tokens": 20000, "completion_tokens": 1000, "total_tokens": 21000},
    }
    return 200, json.dumps(reply).encode()


def error(status: int, code: str, message: str = "no") -> tuple[int, bytes]:
    return status, json.dumps({"error": {"code": code, "message": message}}).encode()


def ask(**changes: Any) -> Reply:
    llm = create_llm(settings(**changes))
    assert llm
    images = (LabelledImage("P1", b"jpeg"),)
    return llm.ask(system="Copy.", prompt="Go.", schema=schema(), images=images)


def test_request_and_reply(service: Service) -> None:
    service.replies = [answer()]
    reply = ask(llm_inr_per_m_input=Decimal(35), llm_inr_per_m_output=Decimal(90))
    ((headers, body),) = service.calls
    assert headers["api-subscription-key"] == KEY
    assert body["model"] == "gemma4"
    assert body["reasoning_effort"] == "none"
    url = "data:image/jpeg;base64," + base64.b64encode(b"jpeg").decode()
    assert body["messages"] == [
        {"role": "system", "content": "Copy."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Page P1:"},
                {"type": "image_url", "image_url": {"url": url, "detail": "high"}},
                {"type": "text", "text": "Go."},
            ],
        },
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "strict": True, "schema": schema()},
    }
    assert reply.data == {"pages": []}
    assert (reply.model_id, reply.input_tokens, reply.output_tokens) == ("gemma4", 20000, 1000)
    assert reply.cost_inr == Decimal("0.79")


def test_cost_is_unknown_without_prices(service: Service) -> None:
    service.replies = [answer()]
    assert ask().cost_inr is None


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_one_more_try_when_busy(service: Service, status: int) -> None:
    service.replies = [error(status, "busy"), answer()]
    assert ask().data == {"pages": []}
    service.replies = [error(status, "busy"), error(status, "busy")]
    with pytest.raises(LlmError, match="busy"):
        ask()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "invalid_request_error"),
        (402, "insufficient_quota_error"),
        (403, "invalid_api_key_error"),
        (429, "insufficient_quota_error"),
        (429, "seat_budget_exhausted_error"),
    ],
)
def test_refusals_are_not_repeated(service: Service, status: int, code: str) -> None:
    service.replies = [error(status, code, "Geeta Menon is not valid")]
    with pytest.raises(LlmError) as failure:
        ask()
    assert str(failure.value) == code  # the message could repeat a patient's details
    assert len(service.calls) == 1


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"error": "x"}', b""])
def test_errors_in_another_format(service: Service, body: bytes) -> None:
    service.replies = [(404, body)]
    with pytest.raises(LlmError, match="HTTP_404"):
        ask()


def test_redirects_are_not_followed(service: Service) -> None:
    service.replies = [(302, b"")]
    with pytest.raises(LlmError, match="HTTP_302"):
        ask()
    assert len(service.calls) == 1


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (answer("{}", "length"), "length"),
        (answer("{}", "content_filter"), "content_filter"),
        (answer('{"pages": ['), "not JSON"),
        (answer(None), "not JSON"),
        (answer("[]"), "not a JSON object"),
        ((200, b"<html>"), "unknown format"),
        ((200, b"[]"), "unknown format"),
        ((200, b'{"choices": []}'), "unknown format"),
    ],
)
def test_unusable_answers(service: Service, reply: tuple[int, bytes], why: str) -> None:
    service.replies = [reply]
    with pytest.raises(LlmError, match=why):
        ask()


def test_a_timeout_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def slow(*_: Any, **kwargs: Any) -> None:
        calls.append(kwargs["timeout"])
        raise TimeoutError

    monkeypatch.setattr(sarvam._opener, "open", slow)
    with pytest.raises(LlmError, match="TimeoutError"):
        ask()
    assert calls == [sarvam.TIMEOUT_SECONDS]


def test_too_large_is_not_sent(service: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sarvam, "MAX_REQUEST_BYTES", 100)
    with pytest.raises(LlmError, match="too large"):
        ask()
    assert not service.calls


@pytest.mark.parametrize("model", ["glm5.3", "in.vendor.model", "GEMMA4"])
def test_only_checked_models(model: str) -> None:
    with pytest.raises(ResidencyError, match="gemma4"):
        create_llm(settings(llm_model=model))


def test_incomplete_settings() -> None:
    with pytest.raises(ValueError, match="LLM_MODEL"):
        create_llm(settings(llm_model=""))
    with pytest.raises(ValueError, match="SARVAM_API_KEY"):
        create_llm(settings(sarvam_api_key=""))


def test_the_key_is_never_shown() -> None:
    assert KEY not in repr(settings())
    with pytest.raises(LlmError) as failure:
        ask(sarvam_api_key="secret\nkey")
    assert "secret" not in str(failure.value)
    assert failure.value.__cause__ is None
