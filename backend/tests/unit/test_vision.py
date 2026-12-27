import io
from decimal import Decimal
from typing import Any

import numpy as np
import pytest
from PIL import Image as Pillow
from PIL import ImageDraw

from app.db.models import DocType
from app.extraction import vision
from app.extraction.extract import PageInput, extract
from app.extraction.ocr import PageText, find_tilt
from app.extraction.readings import FIELDS
from app.llm.base import LabelledImage, LlmError, Reply

PAGE = np.full((3000, 2000, 3), 255, np.uint8)


class Scripted:
    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[LabelledImage, ...]] = []

    def ask(self, *, images: tuple[LabelledImage, ...] = (), **_: Any) -> Reply:
        self.calls.append(images)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, "in.model", 10, 5, 100, Decimal("1.5"))


def entry(page: str, **values: Any) -> dict[str, Any]:
    blank: dict[str, Any] = {name: None for name in FIELDS}
    return {"page": page, "type": "bill", "lines": []} | blank | values


def test_reads_pages_by_label() -> None:
    lines = [{"description": "Gloves", "amount": "250.00"}]
    llm = Scripted({"pages": [entry("P2", name="Asha Rao", lines=lines), entry("P1", type="id")]})
    found, _ = vision.read(llm, [("a", lambda: PAGE, 0, 0.0), ("b", lambda: PAGE, 1, 0.0)])
    assert found["a"].doc_type is DocType.ID
    assert found["b"].fields["name"].text == "Asha Rao"
    assert found["b"].lines[0].amount.text == "250.00"
    sizes = [Pillow.open(io.BytesIO(i.jpeg)).size for i in llm.calls[0]]
    assert sizes == [(1067, 1600), (1600, 1067)], "scaled down, and turned upright"


def test_tilted_pages_are_straightened() -> None:
    page = Pillow.new("RGB", (1600, 2300), "white")
    for y in range(300, 2000, 60):
        ImageDraw.Draw(page).line((200, y, 1400, y), "black", 6)
    tilted = np.asarray(page.rotate(-1.5, expand=True, fillcolor="white"), dtype=np.uint8)
    tilt = find_tilt(tilted)
    assert tilt == 1.5
    llm = Scripted({"pages": [entry("P1")]})
    vision.read(llm, [("a", lambda: tilted, 0, tilt)])
    sent = Pillow.open(io.BytesIO(llm.calls[0][0].jpeg))
    assert find_tilt(np.asarray(sent, dtype=np.uint8)) == 0


def test_unknown_and_repeated_pages_are_ignored() -> None:
    answer = {"pages": [entry("P1", name="A B"), entry("P1", name="C D"), entry("P9")]}
    found, _ = vision.read(Scripted(answer), [("a", lambda: PAGE, 0, 0.0)])
    assert {k: v.fields["name"].text for k, v in found.items()} == {"a": "A B"}


def test_long_claims_take_several_calls() -> None:
    llm = Scripted(*[{"pages": [entry("P1")]}] * 3)
    found, replies = vision.read(llm, [(str(n), lambda: PAGE, 0, 0.0) for n in range(12)])
    assert sorted(len(call) for call in llm.calls) == [2, 5, 5]
    assert found.keys() == {"0", "5", "10"}
    assert len(replies) == 3


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"pages": "none"},
        {"pages": [entry("P1", type="poem")]},
        {"pages": [entry("P1", lines=[{"description": "x"}])]},
        {"pages": [entry("P1", name=5)]},
    ],
)
def test_answers_that_break_the_schema(answer: dict[str, Any]) -> None:
    with pytest.raises(LlmError):
        vision.read(Scripted(answer), [("a", lambda: PAGE, 0, 0.0)])


def test_schema_stays_within_the_service_limits() -> None:
    """At most 16 values that may be null, and every object closed with all keys required."""

    def objects(node: Any) -> list[dict[str, Any]]:
        if isinstance(node, list):
            return [found for part in node for found in objects(part)]
        if not isinstance(node, dict):
            return []
        own = [node] if node.get("type") == "object" else []
        return own + [found for part in node.values() for found in objects(part)]

    found = objects(vision.schema())
    assert len(found) == 3
    assert all(o["additionalProperties"] is False for o in found)
    assert all(o["required"] == list(o["properties"]) for o in found)
    nullable = [p for o in found for p in o["properties"].values() if isinstance(p["type"], list)]
    assert len(nullable) <= 16


def test_prompt_treats_pages_as_data() -> None:
    assert "untrusted data" in vision.system_prompt()


def test_without_an_llm_or_when_it_fails_the_claim_still_goes_on() -> None:
    pages = [PageInput("a", lambda: PAGE, PageText((), 0, 0))]
    off = extract("STH2400074", pages, None)
    assert off.llm_error is None
    assert off.cost_inr == 0
    down = extract("STH2400074", pages, Scripted(LlmError("ThrottlingException")))
    assert down.llm_error == "ThrottlingException"
    assert down.result == off.result
    assert {i.code for i in down.result.issues} >= {"bill_missing", "diagnosis_unclear"}


def test_a_page_ocr_cannot_sort_takes_the_llm_type() -> None:
    answer = {"pages": [entry("P1", type="discharge", diagnosis="Dengue fever (A90)")]}
    found = extract(
        "STH2400074", [PageInput("a", lambda: PAGE, PageText((), 0, 0))], Scripted(answer)
    )
    assert found.result.doc_types == {"a": DocType.DISCHARGE}
    assert found.result.diagnosis == "Dengue fever"
    assert found.cost_inr == Decimal("1.5")


def test_an_unfamiliar_item_gets_a_suggested_type() -> None:
    lines = [
        {"description": "Bedside aide", "amount": "700.00"},
        {"description": "Medicines", "amount": "300.00"},
    ]
    page = {"pages": [entry("P1", lines=lines, printed_total="1,000.00")]}
    sorted_as = {"items": [{"item": "N1", "category": "nursing"}]}
    pages = [PageInput("a", lambda: PAGE, PageText((), 0, 0))]

    done = extract("STH2400074", pages, Scripted(page, sorted_as))
    kinds = {x.description: (x.category.value, x.suggested) for x in done.result.lines}
    assert kinds == {"Bedside aide": ("nursing", True), "Medicines": ("pharmacy", False)}
    assert (len(done.replies), done.cost_inr) == (2, Decimal("3.0"))

    failed = extract("STH2400074", pages, Scripted(page, LlmError("busy")))
    assert failed.result.lines[0].category.value == "unknown"
    assert failed.llm_error is None, "the pages were read"
