"""The LLM may only explain. Whatever it makes up is dropped before anyone sees it."""

from decimal import Decimal
from typing import Any

import pytest

from app.domain.models import ClaimType, Decision
from app.explain.explain import Given, GivenItem, GivenStep, ask, check, system_prompt
from app.llm.base import LlmError, Reply
from app.rules.clauses import clause

PLAN = "Starr Family Floater"
ROOM = "Reduced to 55.56% because the room rate of ₹10,800 is above the ₹6,000 limit (4.1, 4.2)."
CASE = Given(
    plan=PLAN,
    claim_type=ClaimType.INPATIENT,
    decision=Decision.PARTIAL,
    billed=Decimal(90000),
    payable=60000,
    steps=(
        GivenStep(
            label="4 bill lines",
            change=Decimal(-28800),
            total=Decimal(61200),
            clauses=("4.1", "4.2"),
            reason=ROOM,
        ),
        GivenStep(
            label="1 bill line",
            change=Decimal(-1200),
            total=Decimal(60000),
            clauses=("5.1",),
            reason="Non-payable item (5.1).",
        ),
    ),
    items=(GivenItem(item="Gloves", billed=Decimal(1200), payable=Decimal(0), clauses=("5.1",)),),
    clauses={n: clause(PLAN, n).text for n in ("4.1", "4.2", "5.1")},
)
SUMMARY = "The room cost ₹10,800 a day against a limit of ₹6,000, so ₹60,000 is payable."
QUOTE = "Room rent is payable up to INR 6,000 per day for a normal room"


def entry(
    number: str = "4.1", quote: str = QUOTE, meaning: str = "Rooms have a daily limit."
) -> Any:
    return {"clause": number, "quote": quote, "meaning": meaning}


def answer(summary: str = SUMMARY, *entries: Any) -> dict[str, Any]:
    return {"summary": summary, "clauses": list(entries)}


def test_a_true_answer_is_kept() -> None:
    kept = check(
        CASE, answer(SUMMARY, entry(), entry("5.1", "admission kit, toiletries, attendant charges"))
    )
    assert kept.summary == SUMMARY
    assert set(kept.clauses) == {"4.1", "5.1"}
    assert kept.clauses["4.1"].quote == QUOTE
    assert kept.dropped == ()


def test_line_breaks_in_a_quote_do_not_matter() -> None:
    kept = check(CASE, answer(SUMMARY, entry(quote=QUOTE.replace("payable up", "payable\n  up"))))
    assert kept.clauses["4.1"].quote == QUOTE


@pytest.mark.parametrize(
    "wrong",
    [
        entry(quote="Room rent is payable up to INR 9,000 per day for a normal room"),
        entry(quote="Room rent is always paid in full by the company"),
        entry(quote=clause("Starr Senior Care", "4.1").text),  # another plan's wording
        entry("4.2"),  # a real quote, but from clause 4.1
        entry("5.2", clause(PLAN, "5.2").text),  # a real clause that this claim does not cite
        entry("9.9"),
        entry(quote="Room rent"),  # too short to show anything
        entry(quote=""),
        entry(quote="oom rent is payable up to INR 6,000 per day"),
        entry(meaning="Rooms are paid up to ₹7,000 a day."),
        entry(meaning="The limit is 12 percent."),
        entry(meaning="  "),
        entry(meaning="x" * 1000),
    ],
)
def test_a_made_up_quote_or_meaning_is_dropped(wrong: Any) -> None:
    kept = check(CASE, answer(SUMMARY, wrong))
    assert kept.clauses == {}
    assert len(kept.dropped) == 1
    assert kept.summary == SUMMARY, "the rest is still good"


def test_a_clause_may_name_its_own_figures_but_the_summary_may_not() -> None:
    icu = "An ICU room has a limit of INR 12,000."
    assert check(CASE, answer(icu, entry(meaning=icu))).clauses["4.1"].meaning == icu
    assert check(CASE, answer(icu)).summary is None


@pytest.mark.parametrize(
    "summary",
    [
        "₹60,001 is payable.",
        "Rs. 61,000 is payable.",
        "INR 600 is payable.",
        "61000 is payable.",
        "₹6 is payable.",
        "₹55.56 was taken off.",  # a percentage, not an amount
        "The charges were cut to 60%.",
        "₹60 thousand is payable.",
        "Sixty thousand rupees is payable.",
        "1 lakh is payable.",
        "₹60k is payable.",
        "₹६१ is payable.",
        "Clause 5.2 excludes this.",
        "The claim is approved.",
        "This claim should be rejected.",
        "",
        "x" * 2000,
    ],
)
def test_a_summary_with_a_made_up_figure_or_a_decision_is_dropped(summary: str) -> None:
    kept = check(CASE, answer(summary, entry()))
    assert kept.summary is None
    assert "4.1" in kept.clauses


@pytest.mark.parametrize(
    "summary",
    [
        "Of ₹90,000 billed, Rs 28,800 and ₹1,200.00 were taken off.",
        "Charges tied to the room were paid at 55.56% (4.1, 4.2).",
        "Gloves are not covered under clause 5.1.",
    ],
)
def test_figures_from_the_trace_are_fine(summary: str) -> None:
    assert check(CASE, answer(summary)).summary == summary


@pytest.mark.parametrize(
    "data", [{}, {"summary": 5, "clauses": []}, {"summary": "", "clauses": [{"clause": "4.1"}]}]
)
def test_an_answer_that_breaks_the_schema(data: dict[str, Any]) -> None:
    with pytest.raises(LlmError):
        check(CASE, data)


class Recorder:
    def __init__(self) -> None:
        self.prompt = ""

    def ask(self, *, prompt: str, schema: dict[str, Any], **_: Any) -> Reply:
        self.prompt = prompt
        choices = schema["properties"]["clauses"]["items"]["properties"]["clause"]["enum"]
        assert choices == ["4.1", "4.2", "5.1"]
        return Reply(answer(SUMMARY, entry()), "in.model", 10, 5, 100, None)


def test_the_llm_gets_the_finished_result_and_the_clauses() -> None:
    llm = Recorder()
    kept, reply = ask(llm, CASE)
    assert kept.summary == SUMMARY
    assert reply.model_id == "in.model"
    for part in (ROOM, "₹60,000", "Gloves", QUOTE):
        assert part in llm.prompt
    assert "Do not" in system_prompt()
