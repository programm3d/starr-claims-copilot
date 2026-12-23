"""Fraud and quality checks. See docs/specs/FRAUD.md. Pure and deterministic; no LLM.

A flag is an accusation, so a value that may simply be misread never raises one. It adds an
Issue instead, which still sends the claim to an officer.
"""

import re
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal

from app.domain.models import Finding, FraudFlag, Issue, Severity
from app.domain.money import money
from app.fraud.models import (
    BillReading,
    ClaimEvidence,
    FraudResult,
    IndexedBill,
    Reading,
    Source,
)

TITLES = frozenset({"mr", "mrs", "ms", "miss", "dr", "shri", "smt"})
STAY_SOURCES = (Source.BILL, Source.DISCHARGE)


def normalize_bill_no(text: str | None) -> str:
    """Uppercase, no spaces, one kind of separator. Empty if there is nothing to compare."""
    joined = re.sub(r"[\\|/\-\u2013]+", "/", re.sub(r"\s", "", text or "").upper())
    return joined.strip("/")


class _Report:
    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.issues: list[Issue] = []

    def flag(self, flag: FraudFlag, message: str, **evidence: str) -> None:
        text = f"{message} See clause 7.4."
        self._find(flag.value, Severity.FLAG, text, evidence)

    def info(self, code: str, message: str, **evidence: str) -> None:
        self._find(code, Severity.INFO, message, evidence)

    def doubt(self, code: str, message: str) -> None:
        self.issues.append(Issue(code=code, message=message))

    def _find(self, code: str, severity: Severity, message: str, evidence: dict[str, str]) -> None:
        self.findings.append(
            Finding(code=code, severity=severity, message=message, evidence=evidence)
        )


def check(evidence: ClaimEvidence) -> FraudResult:
    report = _Report()
    bills = tuple(dict.fromkeys(evidence.bills))  # copies of one bill are normal
    admitted, discharged = _check_dates(evidence, bills, report)
    _check_duplicates(evidence, bills, admitted, discharged, report)
    _check_totals(bills, report)
    certain = any(
        r.admitted == admitted and "admitted" not in r.doubtful for r in evidence.readings
    )
    name = _check_identity(evidence.readings, admitted if certain else None, report)
    raised = {f.code for f in report.findings if f.severity is Severity.FLAG}
    return FraudResult(
        flags=tuple(flag for flag in FraudFlag if flag.value in raised),
        findings=tuple(report.findings),
        issues=tuple(report.issues),
        patient_name=name,
        admitted=admitted,
        discharged=discharged,
    )


# Duplicate bills


def _check_duplicates(
    evidence: ClaimEvidence,
    bills: Iterable[BillReading],
    admitted: date | None,
    discharged: date | None,
    report: _Report,
) -> None:
    me = (evidence.received_at, evidence.claim_id)
    earlier = sorted(
        (
            seen
            for seen in evidence.index
            if seen.claim_id != evidence.claim_id and (seen.received_at, seen.claim_id) < me
        ),
        key=lambda seen: (seen.received_at, seen.claim_id),
    )
    for bill in bills:
        number = normalize_bill_no(bill.bill_no)
        if not number:
            message = "The bill number was not found, so reuse could not be checked."
            report.doubt("bill_number_missing", message)
            continue
        original = next((s for s in earlier if normalize_bill_no(s.bill_no) == number), None)
        if original:
            report.flag(
                FraudFlag.DUPLICATE_BILL,
                f"Bill {number} was already used in claim {original.claim_id}.",
                bill_no=number,
                claim_id=original.claim_id,
            )
            continue
        twin = next(
            (s for s in earlier if _same_stay(s, evidence, bill, admitted, discharged)), None
        )
        if twin:
            report.info(
                "similar_claim",
                f"Claim {twin.claim_id} has the same policy, dates and total.",
                claim_id=twin.claim_id,
            )


def _same_stay(
    seen: IndexedBill,
    evidence: ClaimEvidence,
    bill: BillReading,
    admitted: date | None,
    discharged: date | None,
) -> bool:
    return (
        admitted is not None
        and discharged is not None
        and seen.policy_number == evidence.policy_number
        and (seen.admitted, seen.discharged) == (admitted, discharged)
        and seen.line_total == bill.line_total
    )


# Totals


def _check_totals(bills: Iterable[BillReading], report: _Report) -> None:
    for bill in bills:
        if bill.printed_total is None:
            report.doubt("printed_total_missing", "The printed total on the bill was not found.")
        elif bill.printed_total != bill.line_total:
            message = (
                f"The bill lines add up to {_exact(bill.line_total)} "
                f"but the printed total is {_exact(bill.printed_total)}."
            )
            if bill.amounts_agree:
                report.flag(
                    FraudFlag.TOTAL_MISMATCH,
                    message,
                    line_total=str(bill.line_total),
                    printed_total=str(bill.printed_total),
                )
            else:
                report.doubt("low_confidence_total", f"{message} The amounts may be misread.")


def _exact(amount: Decimal) -> str:
    """Never hide a difference of paise behind rounding."""
    return money(amount) if amount == amount.to_integral_value() else f"₹{amount}"


# Dates


def _check_dates(
    evidence: ClaimEvidence, bills: tuple[BillReading, ...], report: _Report
) -> tuple[date | None, date | None]:
    """Returns the stay to use for the rest of the claim."""
    stays = [r for source in STAY_SOURCES for r in evidence.readings if r.source is source]
    # A date in doubt is used only if no page shows a certain one.
    by_admitted = sorted(stays, key=lambda r: "admitted" in r.doubtful)
    by_discharged = sorted(stays, key=lambda r: "discharged" in r.doubtful)
    admitted = next((r.admitted for r in by_admitted if r.admitted), None)
    impossible = [r for r in stays if _impossible(r)]
    surely = [r for r in impossible if not r.doubtful & {"admitted", "discharged"}]

    if surely:
        worst = surely[0]
        report.flag(
            FraudFlag.IMPOSSIBLE_DATES,
            f"The {worst.source.value} shows discharge on {worst.discharged:%d %b %Y}, "
            f"before admission on {worst.admitted:%d %b %Y}.",
            admitted=str(worst.admitted),
            printed_discharge=str(worst.discharged),
        )
    elif impossible:
        message = "Discharge reads as before admission, but the dates may be misread."
        report.doubt("low_confidence_dates", message)

    if impossible:
        days = next((b.room_days for b in bills if b.room_days), None)
        if admitted and days:
            return admitted, admitted + timedelta(days=days)
        possible = (r.discharged for r in by_discharged if r.discharged and r not in impossible)
        return admitted, next(possible, None)

    discharged = next((r.discharged for r in by_discharged if r.discharged), None)
    if (
        len({r.admitted for r in stays if r.admitted}) > 1
        or len({r.discharged for r in stays if r.discharged}) > 1
    ):
        message = "The bill and the discharge summary show different dates."
        report.doubt("dates_disagree", message)
    if admitted and any(b.bill_date and b.bill_date < admitted for b in bills):
        report.info("bill_before_admission", "The bill is dated before admission.")
    if admitted and discharged and any(not admitted <= d <= discharged for d in evidence.lab_dates):
        report.info("lab_outside_stay", "A lab report is dated outside the stay.")
    return admitted, discharged


def _impossible(reading: Reading) -> bool:
    return bool(reading.admitted and reading.discharged and reading.discharged < reading.admitted)


# Names and ages


def _check_identity(
    readings: tuple[Reading, ...], admitted: date | None, report: _Report
) -> str | None:
    named = [r for r in readings if r.name and _tokens(r.name)]
    main = _most_shared(named)
    problems: list[str] = []
    if main:
        for other in named:
            unsure = "name" in main.doubtful | other.doubtful
            if same_person(main.name or "", other.name or "", allow_typo=unsure):
                continue
            message = (
                f"The {main.source.value} names {main.name}, "
                f"but the {other.source.value} names {other.name}."
            )
            if unsure:
                report.doubt("low_confidence_name", f"{message} The name may be misread.")
            else:
                problems.append(message)

    problems += _age_problems(readings, admitted, report)
    if problems:
        report.flag(FraudFlag.NAME_AGE_MISMATCH, " ".join(problems))
    return main.name if main else None


def _most_shared(named: list[Reading]) -> Reading | None:
    """The reading most others agree with; then the surest; then the first."""

    def score(reading: Reading) -> tuple[int, bool]:
        agree = sum(same_person(reading.name or "", other.name or "") for other in named)
        return agree, "name" not in reading.doubtful

    return max(named, key=score, default=None)


def _age_problems(
    readings: tuple[Reading, ...], admitted: date | None, report: _Report
) -> list[str]:
    """Hospitals often print year minus birth year, so a gap of one year is normal."""
    main = next((r for r in readings if r.age is not None), None)
    if main is None or main.age is None:
        return []
    problems = []
    for other in readings:
        candidates = [("age", other.age)]
        if other.birth_year and admitted:
            candidates.append(("birth_year", admitted.year - other.birth_year))
        for field, age in candidates:
            if age is None or abs(age - main.age) <= 1:
                continue
            how = "gives age" if field == "age" else "gives a birth date that means age"
            message = (
                f"The {main.source.value} gives age {main.age}, "
                f"but the {other.source.value} {how} {age}."
            )
            if "age" in main.doubtful or field in other.doubtful:
                report.doubt("low_confidence_age", f"{message} The age may be misread.")
            else:
                problems.append(message)
    return problems


def _tokens(name: str) -> list[str]:
    """Lowercase words without titles, with letters that scans confuse folded together."""
    words = re.findall(r"[^\W_]+", name.lower())
    kept = [word for word in words if word not in TITLES]
    return [
        word.replace("rn", "m").replace("0", "o").replace("l", "i").replace("1", "i")
        for word in kept
    ]


def same_person(a: str, b: str, *, allow_typo: bool = False) -> bool:
    """True if every word of the shorter name is in the longer one, in any order.

    An initial matches a full word. `allow_typo` accepts one wrong letter per word.
    """
    short, long = sorted((_tokens(a), _tokens(b)), key=len)
    if not short:
        return False
    remaining = list(long)
    # Longest words first, so an initial cannot take the partner of a full word.
    for word in sorted(short, key=len, reverse=True):
        match = next((w for w in remaining if w == word), None) or next(
            (w for w in remaining if _loosely_equal(word, w, allow_typo)), None
        )
        if match is None:
            return False
        remaining.remove(match)
    return True


def _loosely_equal(a: str, b: str, allow_typo: bool) -> bool:
    if len(a) == 1 or len(b) == 1:
        return a[0] == b[0]
    return allow_typo and _within_one_edit(a, b)


def _within_one_edit(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    if len(long) - len(short) > 1:
        return False
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    if len(short) == len(long):
        return short[i + 1 :] == long[i + 1 :]
    return short[i:] == long[i + 1 :]
