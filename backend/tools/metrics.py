"""What the evals count. No files, no pipeline: only answers compared with the truth."""

import statistics
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.domain.models import FraudFlag

FIELDS = ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")


@dataclass(frozen=True)
class Answer:
    fields: dict[str, Any]
    lines: tuple[tuple[str, int], ...]
    """Category and amount."""
    decision: str
    payable: int
    clauses: tuple[str, ...]
    flags: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    name: str
    truth: Answer
    ours: Answer
    seconds: dict[str, float] = field(default_factory=dict)
    cost_inr: float = 0


@dataclass(frozen=True)
class Tally:
    right: int = 0
    found: int = 0
    expected: int = 0

    def __add__(self, other: "Tally") -> "Tally":
        return Tally(
            self.right + other.right, self.found + other.found, self.expected + other.expected
        )

    @property
    def precision(self) -> float | None:
        return self.right / self.found if self.found else None

    @property
    def recall(self) -> float | None:
        return self.right / self.expected if self.expected else None

    @property
    def f1(self) -> float | None:
        both = self.found + self.expected
        return 2 * self.right / both if both else None

    def numbers(self) -> dict[str, float | None]:
        return {"precision": _r(self.precision), "recall": _r(self.recall), "f1": _r(self.f1)}


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def _plain(value: Any) -> str | None:
    if isinstance(value, Decimal):
        value = value.normalize().__format__("f")
    return None if value is None else "".join(str(value).split()).casefold()


def tally_fields(ours: dict[str, Any], truth: dict[str, Any]) -> dict[str, Tally]:
    """A wrong value was found and was expected, but is not right: it costs both ways."""
    tallies = {}
    for name in FIELDS:
        got, want = _plain(ours.get(name)), _plain(truth.get(name))
        tallies[name] = Tally(
            int(want is not None and got == want), int(got is not None), int(want is not None)
        )
    return tallies


def tally_lists(ours: Iterable[Any], truth: Iterable[Any]) -> Tally:
    got, want = Counter(ours), Counter(truth)
    return Tally((got & want).total(), got.total(), want.total())


def _add(tallies: Iterable[Tally]) -> Tally:
    return sum(tallies, Tally())


def all_right(case: Case) -> bool:
    ours, truth = case.ours, case.truth
    return (ours.decision, ours.payable) == (truth.decision, truth.payable) and all(
        t.right == t.found == t.expected for t in tally_fields(ours.fields, truth.fields).values()
    )


def summary(cases: Sequence[Case]) -> dict[str, Any]:
    fields = [tally_fields(c.ours.fields, c.truth.fields) for c in cases]
    off = [abs(c.ours.payable - c.truth.payable) for c in cases]
    table: dict[str, Counter[str]] = {}
    for c in cases:
        table.setdefault(c.truth.decision, Counter())[c.ours.decision] += 1
    return {
        "claims": len(cases),
        "fields": {name: _add(f[name] for f in fields).numbers() for name in FIELDS}
        | {"all": _add(t for f in fields for t in f.values()).numbers()},
        "lines": _add(tally_lists(c.ours.lines, c.truth.lines) for c in cases).numbers(),
        "payable": {
            "exact": off.count(0),
            "mean_error": round(statistics.fmean(off), 2),
            "largest_error": max(off),
        },
        "decisions": {
            "right": sum(c.ours.decision == c.truth.decision for c in cases),
            "table": {want: dict(got) for want, got in table.items()},
        },
        "clauses": _add(tally_lists(c.ours.clauses, c.truth.clauses) for c in cases).numbers(),
        "fraud": {flag.value: _fraud(cases, flag.value) for flag in FraudFlag},
        "wrong_without_an_officer": [
            c.name for c in cases if c.ours.decision != "query" and not all_right(c)
        ],
        "sent_to_an_officer_needlessly": [
            c.name for c in cases if c.ours.decision == "query" != c.truth.decision
        ],
    }


def _fraud(cases: Sequence[Case], flag: str) -> dict[str, float | None]:
    tally = Tally(
        sum(flag in c.ours.flags and flag in c.truth.flags for c in cases),
        sum(flag in c.ours.flags for c in cases),
        sum(flag in c.truth.flags for c in cases),
    )
    return {
        "planted": tally.expected,
        "caught": tally.right,
        "false_alarms": tally.found - tally.right,
        "precision": _r(tally.precision),
        "recall": _r(tally.recall),
    }


def middle_and_slow(values: Sequence[float]) -> tuple[float, float]:
    """The median, and the 90th percentile: 9 of 10 are at most this."""
    ordered = sorted(values)
    return statistics.median(ordered), ordered[-(-9 * len(ordered) // 10) - 1]
