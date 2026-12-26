"""Layouts the reader was not written for. See tools/new_layouts.py for the sets."""

from collections import Counter

import pytest

from tests.layouts import load, score


@pytest.mark.parametrize(("which", "at_least"), [("A", 48), ("B", 36), ("C", 29), ("D", 30)])
def test_right_or_to_an_officer_but_never_wrong(which: str, at_least: int) -> None:
    outcomes = {name: score(claim) for name, claim in load(which).items()}
    assert {n: notes for n, (outcome, notes) in outcomes.items() if outcome == "WRONG"} == {}
    assert Counter(outcome for outcome, _ in outcomes.values())["right"] >= at_least
