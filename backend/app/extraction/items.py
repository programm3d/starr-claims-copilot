"""Asks the LLM what an unfamiliar bill item is. Only a suggestion: an officer checks each one."""

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.domain.models import Category
from app.llm.base import Llm, LlmError, Reply

PROMPT_VERSION = "items_v1"
MAX_NAME = 100


class _Item(BaseModel):
    item: str
    category: Category


class _Answer(BaseModel):
    items: list[_Item]


@lru_cache
def system_prompt() -> str:
    return (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text("utf-8")


def schema(labels: Sequence[str]) -> dict[str, Any]:
    entry = {
        "item": {"type": "string", "enum": list(labels)},
        "category": {"type": "string", "enum": [category.value for category in Category]},
    }
    item = {
        "type": "object",
        "properties": entry,
        "required": list(entry),
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"items": {"type": "array", "items": item}},
        "required": ["items"],
        "additionalProperties": False,
    }


def suggest(llm: Llm, names: Sequence[str]) -> tuple[dict[str, Category], Reply]:
    """By name, without those it could not place."""
    labelled = {f"N{n}": name for n, name in enumerate(dict.fromkeys(names), 1)}
    lines = [f"{label}: {name[:MAX_NAME]}" for label, name in labelled.items()]
    reply = llm.ask(
        system=system_prompt(),
        prompt="Sort these bill items:\n" + "\n".join(lines),
        schema=schema(list(labelled)),
    )
    try:
        answer = _Answer.model_validate(reply.data)
    except ValidationError as exc:
        raise LlmError("the answer does not follow the schema") from exc
    said: dict[str, set[Category]] = {}
    for item in answer.items:
        said.setdefault(item.item, set()).add(item.category)
    found = {}
    for label, name in labelled.items():
        kinds = said.get(label, set())
        if len(kinds) == 1 and Category.UNKNOWN not in kinds:
            (found[name],) = kinds
    return found, reply
