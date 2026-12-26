"""Asks the LLM to say in plain words why a finished result came out as it did.

The result is already saved and nothing here can change it. Every quote and figure is checked, and
what fails is dropped: the reasons written by the rules are always on screen anyway.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.domain.models import ClaimType, Decision, FraudFlag, Model
from app.domain.money import money
from app.llm.base import Llm, LlmError, Reply

PROMPT_VERSION = "explain_v1"
MIN_QUOTE_WORDS = 4
MAX_SUMMARY, MAX_MEANING = 700, 400

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
MONEY_BEFORE = re.compile(r"(?:₹|\brs\.?|\binr|\brupees)\s*$", re.IGNORECASE)
MONEY_AFTER = re.compile(r"\s*(?:rupees|/-)", re.IGNORECASE)
PERCENT_AFTER = re.compile(r"\s*(?:%|per\s?cent)", re.IGNORECASE)
LARGE = re.compile(r"\b(?:hundred|thousand|lakhs?|lacs?|crores?|million)\b|\d\s*(?:k|cr)\b", re.I)
"""Figures in words cannot be compared, so they are not accepted."""
VERDICT = re.compile(r"\b(?:approv|reject|den(?:y|ie)|declin)", re.IGNORECASE)


class GivenStep(Model):
    label: str
    change: Decimal
    total: Decimal
    clauses: tuple[str, ...]
    reason: str


class GivenItem(Model):
    item: str
    billed: Decimal
    payable: Decimal
    clauses: tuple[str, ...]


class Given(Model):
    """All that the LLM sees: no name, claim number, policy number or diagnosis."""

    plan: str
    claim_type: ClaimType
    decision: Decision
    billed: Decimal
    payable: int
    steps: tuple[GivenStep, ...]
    items: tuple[GivenItem, ...]
    clauses: dict[str, str]
    """The cited clauses, as worded in this plan."""
    fraud_flags: tuple[FraudFlag, ...] = ()


class ClauseNote(Model):
    meaning: str
    quote: str


class Explanation(Model):
    summary: str | None
    clauses: dict[str, ClauseNote]
    dropped: tuple[str, ...]
    """What failed a check, and which one."""


class _Entry(BaseModel):
    clause: str
    quote: str
    meaning: str


class _Answer(BaseModel):
    summary: str
    clauses: list[_Entry]


@lru_cache
def system_prompt() -> str:
    return (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text("utf-8")


def schema(numbers: Iterable[str]) -> dict[str, Any]:
    text = {"type": "string"}
    entry = {"clause": {"type": "string", "enum": list(numbers)}, "quote": text, "meaning": text}
    return {
        "type": "object",
        "properties": {
            "summary": text,
            "clauses": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": entry,
                    "required": list(entry),
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "clauses"],
        "additionalProperties": False,
    }


def ask(llm: Llm, given: Given) -> tuple[Explanation, Reply]:
    reply = llm.ask(
        system=system_prompt(),
        prompt=json.dumps(_shown(given), ensure_ascii=False, indent=1),
        schema=schema(given.clauses),
    )
    return check(given, reply.data), reply


def _shown(given: Given) -> dict[str, Any]:
    return {
        "plan": given.plan,
        "claim_type": given.claim_type.value,
        "decision": given.decision.value,
        "billed": money(given.billed),
        "payable": money(Decimal(given.payable)),
        "steps": [
            {
                "what": step.label,
                "taken_off": money(-step.change),
                "left": money(step.total),
                "why": step.reason,
            }
            for step in given.steps
        ],
        "items": [
            {
                "name": item.item,
                "billed": money(item.billed),
                "payable": money(item.payable),
                "clauses": item.clauses,
            }
            for item in given.items
        ],
        "suspected_fraud": [flag.value for flag in given.fraud_flags],
        "clauses": given.clauses,
    }


# Checking the answer


@dataclass(frozen=True)
class _Figures:
    amounts: frozenset[Decimal]
    percents: frozenset[Decimal]
    others: frozenset[Decimal]

    @classmethod
    def of(cls, text: str) -> "_Figures":
        found: dict[str, set[Decimal]] = {"amount": set(), "percent": set(), "other": set()}
        for match in NUMBER.finditer(text):
            number = Decimal(match.group().replace(",", ""))
            before, after = text[: match.start()], text[match.end() :]
            if MONEY_BEFORE.search(before) or MONEY_AFTER.match(after):
                found["amount"].add(number)
            elif PERCENT_AFTER.match(after):
                found["percent"].add(number)
            else:
                found["other"].add(number)
        return cls(*(frozenset(numbers) for numbers in found.values()))

    def cover(self, said: "_Figures") -> bool:
        """An amount must be an amount here too. A bare number may be any of them."""
        everything = self.amounts | self.percents | self.others
        return (
            said.amounts <= self.amounts
            and said.percents <= self.percents
            and said.others <= everything
        )


def check(given: Given, data: dict[str, Any]) -> Explanation:
    try:
        answer = _Answer.model_validate(data)
    except ValidationError as exc:
        raise LlmError("the answer does not follow the schema") from exc
    trace = _trace_text(given)
    dropped = []
    summary: str | None = answer.summary.strip()
    if problem := _summary_problem(summary or "", trace):
        summary = None
        dropped.append(f"summary: {problem}")
    notes: dict[str, ClauseNote] = {}
    for entry in answer.clauses:
        note = ClauseNote(meaning=entry.meaning.strip(), quote=_plain(entry.quote))
        if problem := _note_problem(entry.clause, note, given, trace):
            dropped.append(f"clause {entry.clause[:10]}: {problem}")
        else:
            notes.setdefault(entry.clause, note)
    return Explanation(summary=summary, clauses=notes, dropped=tuple(dropped))


def _summary_problem(summary: str, trace: str) -> str | None:
    if VERDICT.search(summary):
        return "states a decision"
    return _text_problem(summary, trace, MAX_SUMMARY)


def _note_problem(number: str, note: ClauseNote, given: Given, trace: str) -> str | None:
    if number not in given.clauses:
        return "not cited by this claim"
    wording = _plain(given.clauses[number])
    whole_words = re.search(rf"(?<!\w){re.escape(note.quote)}(?!\w)", wording)
    if len(note.quote.split()) < MIN_QUOTE_WORDS or not whole_words:
        return "quote is not in the policy"
    return _text_problem(note.meaning, f"{trace}\n{wording}", MAX_MEANING)


def _text_problem(text: str, source: str, longest: int) -> str | None:
    if not text or len(text) > longest:
        return "empty or too long"
    if LARGE.search(text) or not _Figures.of(source).cover(_Figures.of(text)):
        return "figure is not in the result"
    return None


def _trace_text(given: Given) -> str:
    """Every figure that the rules worked out or named."""
    amounts = [given.billed, Decimal(given.payable)]
    amounts += [amount for step in given.steps for amount in (abs(step.change), step.total)]
    amounts += [amount for item in given.items for amount in (item.billed, item.payable)]
    return "\n".join(
        [
            *(f"₹{amount}" for amount in amounts),
            *(money(amount) for amount in amounts),  # as shown to the LLM, in whole rupees
            *(step.reason for step in given.steps),
            *given.clauses,
        ]
    )


def _plain(text: str) -> str:
    return " ".join(text.split())
