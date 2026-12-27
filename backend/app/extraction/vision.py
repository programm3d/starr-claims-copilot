"""Asks the LLM to read the page images. It copies text; it does not decide or calculate."""

import io
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image as Pillow
from pydantic import BaseModel, ConfigDict, ValidationError

from app.db.models import DocType
from app.extraction.files import Image
from app.extraction.ocr import straighten
from app.extraction.readings import FIELDS, Found, PageReading, RawLine
from app.llm.base import LabelledImage, Llm, LlmError, Reply

PROMPT_VERSION = "extract_v1"
MAX_SIDE = 1600
PAGES_PER_CALL = 5  # Sarvam takes 10 MB per request
CALLS_AT_ONCE = 4

type PageToRead = tuple[str, Callable[[], Image], int, float]
"""Page ID, how to load its image, quarter turns and tilt."""


class _Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    amount: str


@lru_cache
def system_prompt() -> str:
    return (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text("utf-8")


def schema() -> dict[str, Any]:
    def closed(properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    text = {"type": "string"}
    page = {
        "page": text,
        "type": {"type": "string", "enum": [kind.value for kind in DocType]},
        **{name: {"type": ["string", "null"]} for name in FIELDS},
        "lines": {"type": "array", "items": closed({"description": text, "amount": text})},
    }
    return closed({"pages": {"type": "array", "items": closed(page)}})


def read(llm: Llm, pages: Sequence[PageToRead]) -> tuple[dict[str, PageReading], list[Reply]]:
    """Returns readings by page ID."""
    batches = []
    for start in range(0, len(pages), PAGES_PER_CALL):
        # Short labels: the model does not see our IDs, and cannot return one it was not given.
        some = pages[start : start + PAGES_PER_CALL]
        batches.append({f"P{n}": page for n, page in enumerate(some, 1)})

    def ask(batch: dict[str, PageToRead]) -> Reply:
        return llm.ask(
            system=system_prompt(),
            prompt=f"Copy the values from these {len(batch)} pages.",
            schema=schema(),
            images=tuple(
                LabelledImage(label, _jpeg(load(), turns, tilt))
                for label, (_, load, turns, tilt) in batch.items()
            ),
        )

    with ThreadPoolExecutor(CALLS_AT_ONCE) as pool:
        replies = list(pool.map(ask, batches))
    readings: dict[str, PageReading] = {}
    for batch, reply in zip(batches, replies, strict=True):
        for entry in _entries(reply.data):
            if entry.get("page") in batch:
                page_id = batch[entry["page"]][0]
                readings.setdefault(page_id, _reading(page_id, entry))
    return readings, replies


def _entries(data: dict[str, Any]) -> list[dict[str, Any]]:
    entries = data.get("pages")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise LlmError("the answer has no list of pages")
    return entries


def _reading(page_id: str, entry: dict[str, Any]) -> PageReading:
    try:
        lines = [_Line.model_validate(line) for line in entry.get("lines") or []]
        return PageReading(
            page_id=page_id,
            doc_type=DocType(entry.get("type") or DocType.OTHER),
            fields={n: Found(text=entry[n]) for n in FIELDS if entry.get(n)},
            lines=tuple(
                RawLine(description=Found(text=x.description), amount=Found(text=x.amount))
                for x in lines
            ),
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise LlmError("the answer does not follow the schema") from exc


def _jpeg(image: Image, quarter_turns: int, tilt: float) -> bytes:
    """Upright and level: on a page tilted by one degree, amounts were copied one row off."""
    level, _ = straighten(np.ascontiguousarray(np.rot90(image, quarter_turns)), tilt)
    photo = Pillow.fromarray(level)
    photo.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    photo.save(out, "JPEG", quality=90)
    return out.getvalue()
