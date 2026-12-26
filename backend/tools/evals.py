"""Measures the whole product and fails if it got worse.

    python -m tools.evals                    # everything that needs no scans and no LLM
    python -m tools.evals --only 2026.1      # rules only, as before the change request
    python -m tools.evals --scans 20         # reads the scans of gold claims, with times
    python -m tools.evals --scans 20 --llm   # and with the LLM of the settings. This costs money

Writes evals/reports/<date>-<what>.md and .json. Exits 1 if a gate fails, unless --only is used.
"""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from app.domain.models import (
    Adjudication,
    ClaimFacts,
    FraudFlag,
    LineItem,
    Policy,
    Room,
    RoomType,
)
from app.extraction import ocr
from app.llm.create import create_llm
from app.rules.catalog import condition, item_category
from app.rules.engine import adjudicate
from app.rules.ruleset import Ruleset, latest_ruleset, ruleset_for, rulesets
from app.settings import get_settings
from tools.metrics import Case, middle_and_slow, summary
from tools.suites import GOLD, made_up_cases, pack_cases, scanned_cases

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


SETS = ("G", "A", "B", "C", "D", "E", "F")
TITLES = {
    "pack_gold": "Gold claims of the pack",
    "pack_others": "Other 40 claims of the pack",
    "scans": "Gold claims, read from the scans",
} | {f"made_up_{name}": f"Made-up claims, set {name}" for name in SETS}
WHO_SAYS = {
    "pack_gold": "The client's gold set. The rules and the reader were built with these claims",
    "pack_others": "Our own transcription, and amounts from our reference. Also used for building",
    "made_up_G": "What was drawn. Used to improve the reader, after its first score was published",
    "made_up_F": "What was drawn. Used to improve the reader, after its first score was published",
    "made_up_E": "What was drawn. Used to improve the reader, after its first score was published",
    "made_up_A": "What was drawn. Used to improve the reader",
    "made_up_B": "What was drawn. Used to improve the reader",
    "made_up_C": "What was drawn. Used to improve the reader with the LLM",
    "made_up_D": "What was drawn. Day-care claims of 2027",
    "scans": "The client's gold set",
}


def gates(results: dict[str, Any]) -> dict[str, bool]:
    """What must hold before a deployment."""
    rules, new = results["gold_rules"], results["change_request"]
    gold, others = results["pack_gold"], results["pack_others"]
    fraud = [codes for suite in (gold, others) for codes in suite["fraud"].values()]
    checks = {
        "Rules: every gold claim exact": rules["right"] == rules["of"],
        "Rules: every change request case exact": new["right"] == new["of"],
        "Gold: at least 19 of 20 decisions right": gold["decisions"]["right"] >= 19,
        "Gold: at least 19 of 20 amounts exact": gold["payable"]["exact"] >= 19,
        "Pack: every planted fraud caught": all(c["caught"] == c["planted"] for c in fraud),
        "Pack: no false fraud alarm": not any(c["false_alarms"] for c in fraud),
    }
    for suite, numbers in results.items():
        if suite.startswith("made_up"):
            false = [codes["false_alarms"] for codes in numbers["fraud"].values()]
            checks[f"{TITLES[suite]}: no false fraud alarm"] = not any(false)
        if suite.startswith("made_up") or suite == "pack_others":
            unseen = numbers["wrong_without_an_officer"]
            checks[f"{TITLES[suite]}: nothing wrong without an officer"] = not unseen
    return checks


def _percent(value: float | None) -> str:
    return "none" if value is None else f"{value:.1%}"


def suite_report(suite: str, numbers: dict[str, Any]) -> list[str]:
    """One section for people. The JSON file has everything."""
    claims, payable, decisions = numbers["claims"], numbers["payable"], numbers["decisions"]
    wrong, needless = numbers["wrong_without_an_officer"], numbers["sent_to_an_officer_needlessly"]
    lines = [
        f"## {TITLES[suite]} ({claims})",
        "",
        f"Truth: {WHO_SAYS[suite]}.",
        "",
        "| | Precision | Recall | F1 |",
        "|---|---|---|---|",
    ]
    scores = {f"Field {name}": values for name, values in numbers["fields"].items()}
    scores |= {"Bill lines (category and amount)": numbers["lines"]}
    scores |= {"Clauses cited": numbers["clauses"]}
    for name, values in scores.items():
        cells = " | ".join(_percent(values[k]) for k in ("precision", "recall", "f1"))
        lines.append(
            f"| {name.replace('_', ' ').replace('Field all', 'All five fields')} | {cells} |"
        )
    lines += [
        "",
        f"- Payable amount: {payable['exact']}/{claims} exact, ₹{payable['mean_error']:,.0f} off "
        f"on average, ₹{payable['largest_error']:,} at most.",
        f"- Decision: {decisions['right']}/{claims} right.",
        f"- Wrong without an officer seeing it: {len(wrong)}{_names(wrong)}.",
        f"- Sent to an officer though not needed: {len(needless)}{_names(needless)}.",
        "",
        "| Expected decision | Ours |",
        "|---|---|",
    ]
    for want, got in sorted(decisions["table"].items()):
        lines.append(f"| {want} | {', '.join(f'{n} {name}' for name, n in sorted(got.items()))} |")
    lines += ["", "| Fraud | Planted | Caught | False alarms |", "|---|---|---|---|"]
    for code, c in numbers["fraud"].items():
        lines.append(f"| {code} | {c['planted']} | {c['caught']} | {c['false_alarms']} |")
    return [*lines, ""]


def _names(names: Sequence[str]) -> str:
    return f" ({', '.join(names)})" if 0 < len(names) <= 10 else ""


def timing(cases: Sequence[Case]) -> dict[str, Any]:
    steps = {step: [c.seconds[step] for c in cases] for step in cases[0].seconds}
    steps["whole claim"] = [sum(c.seconds.values()) for c in cases]
    return {
        "cpus": len(os.sched_getaffinity(0)),
        "seconds": {
            step: dict(zip(("median", "p90"), map(_two, middle_and_slow(values)), strict=True))
            for step, values in steps.items()
        },
        "inr_per_claim": round(sum(c.cost_inr for c in cases) / len(cases), 4),
    }


def _two(value: float) -> float:
    return round(value, 2)


def timing_report(times: dict[str, Any]) -> list[str]:
    lines = [
        f"## Time and cost of one claim, on {times['cpus']} CPUs",
        "",
        "One claim at a time. Downloads and the insurer's core are left out.",
        "",
        "| Step | Median | 9 of 10 within |",
        "|---|---|---|",
    ]
    lines += [f"| {k} | {v['median']} s | {v['p90']} s |" for k, v in times["seconds"].items()]
    return [*lines, "", f"LLM: ₹{times['inr_per_claim']} a claim.", ""]


def rules_report(only: Ruleset | None, how: str) -> tuple[dict[str, Any], list[str]]:
    gold = gold_differences(only)
    results = [
        (case, made, differences(case, made)) for case in CASES for made in [work_out(case, only)]
    ]
    right = sum(not missed for _, _, missed in results)
    off = [abs(made.payable - case["expect"]["payable"]) for case, made, _ in results]
    lines = [
        "## Rules alone, from checked transcriptions",
        "",
        f"Rules used: {how}.",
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
    numbers = {
        "gold_rules": {"right": 20 - len(gold), "of": 20},
        "change_request": {"right": right, "of": len(CASES)},
    }
    return numbers, [*lines, ""]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=[r.ruleset_version for r in rulesets()])
    parser.add_argument("--scans", type=int, metavar="N", help="read the scans of N gold claims")
    parser.add_argument("--llm", action="store_true", help="with --scans: costs money")
    given = parser.parse_args()
    if given.llm and not given.scans:
        parser.error("--llm needs --scans")

    passed: dict[str, bool] = {}
    if given.scans:
        what = "scans-llm" if given.llm else "scans"
        llm = create_llm(get_settings()) if given.llm else None
        if given.llm and llm is None:
            parser.error("LLM_PROVIDER is none")
        # Loading the OCR model is not part of any claim's time.
        ocr.read(np.full((400, 400, 3), 255, np.uint8))
        cases = list(scanned_cases(list(GOLD)[: given.scans], llm))
        times = timing(cases)
        results = {"scans": summary(cases), "times": times}
        body = suite_report("scans", results["scans"]) + timing_report(times)
    elif given.only:
        what = given.only
        only = next(r for r in rulesets() if r.ruleset_version == given.only)
        results, body = rules_report(only, f"version {given.only} for every claim")
    else:
        what = "all"
        results, rules = rules_report(None, "the version for each admission date")
        suites = pack_cases() | {f"made_up_{name}": made_up_cases(name) for name in SETS}
        results |= {name: summary(cases) for name, cases in suites.items()}
        passed = gates(results)
        body = ["## Gates", "", "| Must hold before a deployment | |", "|---|---|"]
        body += [f"| {name} | {'ok' if good else '**FAILED**'} |" for name, good in passed.items()]
        body += ["", *(line for name in suites for line in suite_report(name, results[name]))]
        body += rules

    command = " ".join(["python -m tools.evals", *sys.argv[1:]])
    head = [f"# Evals, {datetime.now(UTC):%d %b %Y}", "", f"Written by `{command}`.", ""]
    report = "\n".join([*head, *body]).rstrip() + "\n"
    folder = ROOT / "evals" / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now(UTC):%Y-%m-%d}-{what}.md"
    path.write_text(report, "utf-8", newline="\n")
    saved = json.dumps(results | {"gates": passed}, indent=1, ensure_ascii=False)
    path.with_suffix(".json").write_text(saved + "\n", "utf-8", newline="\n")
    print(report)
    return int(not all(passed.values()))


if __name__ == "__main__":
    sys.exit(main())
