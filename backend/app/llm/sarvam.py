"""Calls Sarvam AI's chat API, which says it runs its models in India."""

import base64
import http.client
import json
import time
import urllib.error
import urllib.request
from typing import Any

from app.llm.base import LabelledImage, LlmError, Reply, ResidencyError
from app.llm.cost import cost_inr
from app.settings import Settings

URL = "https://api.sarvam.ai/v2/chat/completions"
# Only models checked to take images and run on Sarvam's own servers, with the least thinking each
# allows. Copying needs none, and one of them returns no answer to a schema while it thinks.
MODELS = {"gemma4": "none", "qwen38-27b": "none", "glm5.3-flash": "low"}
MAX_TOKENS = 16_000
MAX_REQUEST_BYTES = 10 * 1024 * 1024
MAX_REPLY_BYTES = 5_000_000
TIMEOUT_SECONDS = 40  # a claim should be ready in 60; replies took 3 to 56 seconds
RETRY_AFTER_SECONDS = 1.0
RETRY = (429, 500, 502, 503)
NO_RETRY_CODES = ("insufficient_quota_error", "seat_budget_exhausted_error")


class _Refused(Exception):
    """What the service said. It may repeat parts of the request, so it is never logged."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key and the pages to another address."""

    def redirect_request(self, *_: object, **__: object) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirects)


class SarvamLlm:
    def __init__(self, settings: Settings) -> None:
        if settings.llm_model not in MODELS:
            raise ResidencyError(f"with Sarvam, LLM_MODEL must be one of {', '.join(MODELS)}")
        if not settings.sarvam_api_key.get_secret_value():
            raise ValueError("SARVAM_API_KEY is empty. Set it, or set LLM_PROVIDER=none")
        self._settings = settings

    def ask(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        images: tuple[LabelledImage, ...] = (),
    ) -> Reply:
        content: list[dict[str, Any]] = []
        for image in images:
            url = "data:image/jpeg;base64," + base64.b64encode(image.jpeg).decode()
            content.append({"type": "text", "text": f"Page {image.label}:"})
            content.append({"type": "image_url", "image_url": {"url": url, "detail": "high"}})
        content.append({"type": "text", "text": prompt})
        model = self._settings.llm_model
        body = json.dumps(
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "answer", "strict": True, "schema": schema},
                },
                "reasoning_effort": MODELS[model],
                "max_tokens": MAX_TOKENS,
            }
        ).encode()
        if len(body) > MAX_REQUEST_BYTES:
            raise LlmError("the pages are too large for one request")
        started = time.monotonic()
        response = self._post(body)
        return self._reply(response, round((time.monotonic() - started) * 1000))

    def _post(self, body: bytes) -> bytes:
        """One more try when busy. Not after a timeout: the claim should not wait twice."""
        for last in (False, True):
            status, reply = self._send(body)
            if status == 200:
                return reply
            code, message = _error(status, reply)
            if last or status not in RETRY or code in NO_RETRY_CODES:
                break
            time.sleep(RETRY_AFTER_SECONDS)
        raise LlmError(code) from _Refused(message)

    def _send(self, body: bytes) -> tuple[int, bytes]:
        headers = {
            "Content-Type": "application/json",
            "api-subscription-key": self._settings.sarvam_api_key.get_secret_value(),
            "User-Agent": "claims-copilot",
        }
        request = urllib.request.Request(URL, body, headers)
        try:
            try:
                with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                    return response.status, response.read(MAX_REPLY_BYTES)
            except urllib.error.HTTPError as error:
                with error:
                    return error.code, error.read(MAX_REPLY_BYTES)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            # ValueError: a key with a line break in it; the message would show the key.
            raise LlmError(type(getattr(exc, "reason", exc)).__name__) from None

    def _reply(self, body: bytes, latency_ms: int) -> Reply:
        try:
            response = json.loads(body)
            choice = response["choices"][0]
            stop, text = choice["finish_reason"], choice["message"]["content"]
            tokens_in = int(response["usage"]["prompt_tokens"])
            tokens_out = int(response["usage"]["completion_tokens"])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmError("the reply has an unknown format") from exc
        if stop != "stop":
            raise LlmError(f"stopped early: {stop}")
        try:
            data = json.loads(text or "")
        except (ValueError, TypeError) as exc:
            raise LlmError("the answer is not JSON") from exc
        if not isinstance(data, dict):
            raise LlmError("the answer is not a JSON object")
        return Reply(
            data=data,
            model_id=self._settings.llm_model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            latency_ms=latency_ms,
            cost_inr=cost_inr(self._settings, tokens_in, tokens_out),
        )


def _error(status: int, body: bytes) -> tuple[str, str]:
    try:
        error = json.loads(body)["error"]
        return str(error["code"]), str(error.get("message", ""))
    except (ValueError, KeyError, TypeError, AttributeError):
        return f"HTTP_{status}", ""
