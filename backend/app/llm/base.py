"""The one way the app talks to an LLM: images and text in, JSON that follows a schema out."""

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol


class LlmError(Exception):
    """No usable answer: unreachable, refused, cut off or not JSON. Carry on without it."""


class ResidencyError(Exception):
    """The configured model could process data outside India. Never fall back; stop."""


@dataclass(frozen=True)
class LabelledImage:
    label: str
    jpeg: bytes


@dataclass(frozen=True)
class Reply:
    data: dict[str, Any]
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_inr: Decimal | None
    """None when no prices are configured."""


class Llm(Protocol):
    def ask(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        images: tuple[LabelledImage, ...] = (),
    ) -> Reply: ...


def read_answer(text: str | None) -> dict[str, Any]:
    """The JSON object in an answer, without the character NUL, which Postgres cannot store."""
    try:
        data = json.loads(text or "")
    except (ValueError, RecursionError) as exc:
        raise LlmError("the answer is not JSON") from exc
    if not isinstance(data, dict):
        raise LlmError("the answer is not a JSON object")
    cleaned: dict[str, Any] = _without_nul(data)
    return cleaned


def _without_nul(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\0", "")
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    if isinstance(value, dict):
        return {key.replace("\0", ""): _without_nul(item) for key, item in value.items()}
    return value
