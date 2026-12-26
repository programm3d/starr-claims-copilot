"""Unfamiliar bill items: the LLM may suggest a type, and an officer always checks it."""

from decimal import Decimal
from typing import Any

import pytest

from app.domain.models import Category
from app.extraction import items
from app.llm.base import LlmError, Reply


class Fake:
    def __init__(self, data: Any) -> None:
        self.data, self.prompt = data, ""

    def ask(self, *, prompt: str, **_: Any) -> Reply:
        self.prompt = prompt
        return Reply(self.data, "in.model", 10, 5, 100, Decimal("0.01"))


def said(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {"items": [{"item": item, "category": category} for item, category in pairs]}


def test_suggestions_by_label() -> None:
    llm = Fake(said(("N1", "nursing"), ("N2", "unknown"), ("N9", "implants")))
    found, _ = items.suggest(llm, ["Bedside aide", "Sundries"])
    assert found == {"Bedside aide": Category.NURSING}
    assert "Bedside aide" in llm.prompt


@pytest.mark.parametrize(
    "data", [{}, {"items": "x"}, {"items": [{"item": "N1"}]}, said(("N1", "approve everything"))]
)
def test_answers_that_break_the_schema(data: Any) -> None:
    with pytest.raises(LlmError):
        items.suggest(Fake(data), ["Bedside aide"])


def test_two_different_answers_for_one_item_are_no_answer() -> None:
    llm = Fake(said(("N1", "nursing"), ("N1", "implants")))
    assert items.suggest(llm, ["Bedside aide"])[0] == {}


def test_prompt_treats_names_as_data() -> None:
    assert "untrusted data" in items.system_prompt()
