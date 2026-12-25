"""Measures the rules: gold, the whole pack, and the cases written for the change request.

    python -m tools.evals                    # with the rules for each admission date
    python -m tools.evals --only 2026.1      # as before the change request: one version for all

Writes evals/reports/<date>-<rules>.md. Exits 1 if anything is wrong, unless --only is used.
"""

import argparse
import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.models import (
    Adjudication,
    ClaimFacts,
    FraudFlag,
    LineItem,
    Policy,
    Room,
    RoomType,
)
from app.rules.catalog import condition, item_category
from app.rules.engine import adjudicate
from app.rules.ruleset import Ruleset, latest_ruleset, ruleset_for, rulesets

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "1797832538736-starr_claims_v1"
CASES: list[dict[str, Any]] = json.loads(
    (ROOT / "evals" / "change_request.json").read_text("utf-8")
)
"""Expected values worked out by hand from the text of the change request."""


def work_out(case: dict[str, Any], only: Ruleset | None = None) -> Adjudication:
    admitted, room = date.fromisoformat(case["admitted"]), case["room"]
    return adjudicate(
        ClaimFacts(
            lines=_lines(case["lines"]),
            rooms=(
                Room(
                    room_type=RoomType(room["type"]) if room else None,
                    rate=Decimal(room["rate"]) if room else None,
                    days=room["days"] if room else None,
                ),
            ),
            admitted=admitted,
            discharged=date.fromisoformat(case["discharged"]),
            condition=condition(case["diagnosis"]),
            says_day_care=case["summary_says_day_care"],
            network=case["network"],
        ),
        Policy(
            plan=case["plan"],
            age=case["age"],
            sum_insured=Decimal(case["sum_insured"]),
            first_start=date.fromisoformat(case["first_start"]),
        ),
        only or ruleset_for(admitted),
    )


def _lines(rows: list[list[Any]]) -> tuple[LineItem, ...]:
    return tuple(
        LineItem(description=item, category=item_category(item), amount=Decimal(amount))
        for item, amount in rows
    )


def differences(case: dict[str, Any], made: Adjudication) -> dict[str, tuple[Any, Any]]:
    """Ours and expected, where they differ."""
    ours = {
        "claim_type": made.claim_type.value,
        "decision": made.decision.value,
        "payable": made.payable,
        "clauses": list(made.clauses),
        "issues": [issue.code for issue in made.issues],
    }
    return {k: (ours[k], want) for k, want in case["expect"].items() if ours[k] != want}


def gold_differences(only: Ruleset | None) -> dict[str, dict[str, tuple[Any, Any]]]:
    """From the checked transcription, with the real member records.

    Whether a claim is suspected of fraud is taken from gold: that is not what is measured here.
    """
    claims = json.loads((ROOT / "fixtures" / "transcribed_claims.json").read_text("utf-8"))
    core = json.loads((ROOT / "fixtures" / "core_policies.json").read_text("utf-8"))
    wrong = {}
    for gold in json.loads((PACK / "gold_set_20.json").read_text("utf-8")):
        claim = claims[gold["claim_id"]]
        bill, member = claim["bill"], core[claim["policy_number"]]
        made = adjudicate(
            ClaimFacts(
                lines=_lines([[row["item"], row["amount"]] for row in bill["lines"]]),
                rooms=(
                    Room(
                        room_type=RoomType(bill["room_type"].lower()),
                        rate=Decimal(bill["room_rate"]),
                        days=bill["room_days"],
                    ),
                ),
                admitted=date.fromisoformat(gold["admission_date"]),
                discharged=date.fromisoformat(gold["discharge_date"]),
                condition=condition(claim["discharge"]["diagnosis"]),
            ),
            Policy(
                plan=latest_ruleset().plan_for_core_code(member["Plan"]),
                age=int(member["Age"]),
                sum_insured=Decimal(member["SumInsured"]),
                first_start=date.fromisoformat(member["FirstPolicyStartDate"]),
            ),
            only or ruleset_for(date.fromisoformat(gold["admission_date"])),
            fraud_flags=[FraudFlag.TOTAL_MISMATCH] if "7.4" in gold["reason"] else [],
        )
        ours = {
            "decision": made.decision.value,
            "payable_amount": made.payable,
            "policy_clauses": list(made.clauses),
        }
        if missed := {k: (v, gold[k]) for k, v in ours.items() if v != gold[k]}:
            wrong[gold["claim_id"]] = missed
    return wrong


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=[r.ruleset_version for r in rulesets()])
    given = parser.parse_args().only
    only = next((r for r in rulesets() if r.ruleset_version == given), None)
    gold = gold_differences(only)
    results = [
        (case, made, differences(case, made)) for case in CASES for made in [work_out(case, only)]
    ]
    right = sum(not missed for _, _, missed in results)
    off = [abs(made.payable - case["expect"]["payable"]) for case, made, _ in results]
    how = f"version {given} for every claim" if given else "the version for each admission date"
    lines = [
        f"# Rules eval, {datetime.now(UTC):%d %b %Y}",
        "",
        f"Rules used: {how}. Written by `python -m tools.evals`.",
        "",
        "| Suite | Right |",
        "|---|---|",
        f"| Gold: decision, amount and clauses | {20 - len(gold)}/20 |",
        f"| Change request: type, decision, amount, clauses and issues | {right}/{len(CASES)} |",
        "",
        f"Amounts of the change request cases: {off.count(0)}/{len(CASES)} exact, "
        f"₹{sum(off) / len(off):,.0f} off on average, ₹{max(off):,} at most.",
        "",
        "| Case | Expected | Ours | |",
        "|---|---|---|---|",
    ]
    for case, made, missed in results:
        want = case["expect"]
        lines.append(
            f"| {case['name']} | {want['claim_type']}, {want['decision']}, ₹{want['payable']:,} "
            f"| {made.claim_type}, {made.decision}, ₹{made.payable:,} "
            f"| {'wrong: ' + ', '.join(missed) if missed else 'ok'} |"
        )
    lines += [f"\nGold {name}: {missed}" for name, missed in gold.items()]
    report = "\n".join(lines) + "\n"
    folder = ROOT / "evals" / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now(UTC):%Y-%m-%d}-{given or 'by-date'}.md"
    (folder / name).write_text(report, "utf-8", newline="\n")
    print(report)
    return int(not given and bool(gold or right < len(CASES)))


if __name__ == "__main__":
    sys.exit(main())
