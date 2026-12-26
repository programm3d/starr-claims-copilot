"""The eval numbers themselves, on small examples worked out by hand."""

from decimal import Decimal
from typing import Any

import pytest

from app.domain.models import FraudFlag
from tools.evals import gates
from tools.metrics import FIELDS, Answer, Case, Tally, middle_and_slow, summary, tally_fields

FIVE = {
    "patient_name": "Asha Rao",
    "admission_date": "2026-11-01",
    "discharge_date": "2026-11-03",
    "diagnosis": "Pneumonia",
    "total_billed": 1000,
}


def answer(**changes: object) -> Answer:
    values: dict[str, object] = {
        "fields": FIVE,
        "lines": (("room_rent", 600), ("pharmacy", 400)),
        "decision": "approve",
        "payable": 1000,
        "clauses": ("5.1",),
        "flags": (),
    }
    return Answer(**(values | changes))  # type: ignore[arg-type]


def case(name: str = "X", truth: Answer | None = None, **ours: Any) -> Case:
    return Case(name, truth or answer(), answer(**ours))


def test_a_wrong_value_counts_twice_and_a_missing_one_once() -> None:
    ours = FIVE | {"diagnosis": "Typhoid fever", "patient_name": None}
    tally = sum((tally_fields(ours, FIVE)[name] for name in FIELDS), Tally())
    assert tally == Tally(right=3, found=4, expected=5)
    assert (tally.precision, tally.recall) == (0.75, 0.6)
    assert tally.f1 == pytest.approx(2 * 0.75 * 0.6 / (0.75 + 0.6))
    assert Tally().f1 is None


def test_case_and_spaces_do_not_matter_but_letters_do() -> None:
    same = tally_fields(FIVE | {"patient_name": "ASHA  rao "}, FIVE)
    other = tally_fields(FIVE | {"patient_name": "Asha Roa"}, FIVE)
    assert (same["patient_name"].right, other["patient_name"].right) == (1, 0)


@pytest.mark.parametrize(
    ("ours", "right"), [("1000.00", 1), ("1E+3", 1), ("1000.50", 0), ("100", 0)]
)
def test_amounts_are_compared_as_amounts(ours: str, right: int) -> None:
    fields = tally_fields(FIVE | {"total_billed": Decimal(ours)}, FIVE)
    assert fields["total_billed"].right == right


def test_equal_lines_are_counted_as_often_as_they_occur() -> None:
    twice = (("pharmacy", 400), ("pharmacy", 400))
    numbers = summary([case(truth=answer(lines=twice), lines=twice[:1])])
    assert numbers["lines"] == {"precision": 1.0, "recall": 0.5, "f1": 0.6667}


def test_amount_errors_and_confusion() -> None:
    numbers = summary(
        [case("A"), case("B", payable=900), case("C", decision="query", payable=700)],
    )
    assert numbers["payable"] == {"exact": 1, "mean_error": 133.33, "largest_error": 300}
    assert numbers["decisions"]["right"] == 2
    assert numbers["decisions"]["table"] == {"approve": {"approve": 2, "query": 1}}


def test_a_wrong_answer_matters_most_when_no_officer_sees_it() -> None:
    sent = case("sent", decision="query", payable=900)
    unseen = case("unseen", payable=900)
    misread = case("misread", fields=FIVE | {"diagnosis": "Typhoid fever"})
    numbers = summary([case("fine"), sent, unseen, misread])
    assert numbers["wrong_without_an_officer"] == ["unseen", "misread"]
    assert numbers["sent_to_an_officer_needlessly"] == ["sent"]


def test_fraud_is_counted_per_code() -> None:
    planted = answer(flags=("total_mismatch",), decision="query")
    numbers = summary(
        [
            case("caught", planted, flags=("total_mismatch",), decision="query"),
            case("missed", planted),
            case("false", flags=("duplicate_bill",), decision="query"),
        ]
    )["fraud"]
    assert numbers["total_mismatch"] == {
        "planted": 2,
        "caught": 1,
        "false_alarms": 0,
        "precision": 1.0,
        "recall": 0.5,
    }
    assert numbers["duplicate_bill"]["false_alarms"] == 1
    assert numbers["duplicate_bill"]["recall"] is None
    assert list(numbers) == [flag.value for flag in FraudFlag]


def test_middle_and_slow() -> None:
    assert middle_and_slow([5.0, 1.0, 2.0, 3.0, 4.0]) == (3.0, 5.0)
    assert middle_and_slow([float(n) for n in range(1, 21)]) == (10.5, 18.0)


GOOD = {
    "gold_rules": {"right": 20, "of": 20},
    "change_request": {"right": 15, "of": 15},
    "pack_gold": summary([case(str(n)) for n in range(20)]),
    "pack_others": summary([case(str(n)) for n in range(40)]),
}


def failed(**changes: object) -> list[str]:
    return [name for name, passed in gates(GOOD | changes).items() if not passed]


def test_gates_pass_when_all_is_right_and_name_what_broke() -> None:
    assert failed() == []
    assert len(failed(gold_rules={"right": 19, "of": 20})) == 1
    assert len(failed(change_request={"right": 14, "of": 15})) == 1

    def gold(**ours: Any) -> list[str]:
        """Two of the 20 are off; one is allowed."""
        off = [case(str(n), **ours) for n in range(2)]
        return failed(pack_gold=summary([*off, *(case(str(n)) for n in range(18))]))

    assert len(gold(payable=999)) == 1
    assert len(gold(decision="query")) == 1
    false_alarm = [case("0", flags=("duplicate_bill",)), *(case(str(n)) for n in range(39))]
    assert len(failed(pack_others=summary(false_alarm))) == 1
    planted = answer(flags=("duplicate_bill",))
    missed = [case("0", planted), *(case(str(n)) for n in range(39))]
    assert len(failed(pack_others=summary(missed))) == 1
    unseen = [case("0", payable=900), *(case(str(n)) for n in range(39))]
    assert len(failed(pack_others=summary(unseen))) == 1
    assert len(failed(made_up_E=summary(unseen))) == 1
    sent = [case("0", payable=900, decision="query"), *(case(str(n)) for n in range(39))]
    assert failed(made_up_E=summary(sent)) == []
