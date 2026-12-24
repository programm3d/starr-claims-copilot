from decimal import Decimal
from typing import Any

import pytest

from app.extraction.readings import FIELDS
from app.llm import check
from app.llm.base import LlmError, Reply, ResidencyError
from app.settings import Settings


class Answers:
    def __init__(self, name: str | None) -> None:
        self.name = name

    def ask(self, **_: Any) -> Reply:
        page = dict.fromkeys(FIELDS) | {"page": "P1", "type": "bill", "lines": []}
        data = {"pages": [page | {"name": self.name}]}
        return Reply(data, "in.example", 2000, 100, 3000, Decimal("0.7"))


def test_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "create_llm", lambda _: Answers("Asha Rao"))
    assert check.run(Settings()).startswith("OK. in.example")


def test_a_wrong_reading_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "create_llm", lambda _: Answers(None))
    with pytest.raises(LlmError):
        check.run(Settings())


def test_failure_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_: Settings) -> None:
        cause = RuntimeError("Your account is currently being verified.")
        raise ResidencyError("could not check where in.x runs: AccessDeniedException") from cause

    monkeypatch.setattr(check, "create_llm", refuse)
    with pytest.raises(SystemExit, match=r"being verified[\s\S]*bedrock-policy\.json"):
        check.main()
