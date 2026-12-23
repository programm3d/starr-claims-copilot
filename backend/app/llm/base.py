"""The one way the app talks to an LLM: images and text in, JSON that follows a schema out."""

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
