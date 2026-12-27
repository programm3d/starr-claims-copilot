import pytest

from app.llm.base import LlmError, read_answer


def test_hidden_characters_are_dropped() -> None:
    text = r'{"a\u0000": ["x\u0000y", {"b": "\u0000"}], "n": 1}'
    assert read_answer(text) == {"a": ["xy", {"b": ""}], "n": 1}


@pytest.mark.parametrize("text", [None, "", "x", "[]", "3", "[" * 100_000])
def test_anything_else_than_an_object_is_no_answer(text: str | None) -> None:
    with pytest.raises(LlmError):
        read_answer(text)
