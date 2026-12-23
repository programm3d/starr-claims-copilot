"""One misread value by either reader gives the right decision or an officer, never a wrong one."""

import random
import re
from collections import Counter

import pytest

from app.domain.models import Decision
from app.extraction.readings import Found, PageReading, RawLine
from tests.claims import CLAIMS, decide, extracted, llm_readings, ocr_readings

MISTAKES_PER_CLAIM = 40


def misread(text: str, rng: random.Random) -> str:
    """One changed digit or letter, a lost character, or nothing read at all."""
    spots = [i for i, c in enumerate(text) if c.isalnum()]
    if not spots or rng.random() < 0.1:
        return ""
    at = rng.choice(spots)
    if rng.random() < 0.2:
        return text[:at] + text[at + 1 :]
    pool = "0123456789" if text[at].isdigit() else "abcdefghijklmnopqrstuvwxyz"
    return text[:at] + rng.choice(pool.replace(text[at].lower(), "")) + text[at + 1 :]


def spoil(page: PageReading, rng: random.Random) -> tuple[PageReading, str]:
    def change(found: Found) -> Found:
        return found.model_copy(update={"text": misread(found.text, rng)})

    spot = rng.randrange(len(page.fields) + 2 * len(page.lines))
    if spot < len(page.fields):
        name = sorted(page.fields)[spot]
        changed = change(page.fields[name])
        return page.model_copy(update={"fields": page.fields | {name: changed}}), name
    row, part = divmod(spot - len(page.fields), 2)
    lines = list(page.lines)
    old = lines[row]
    lines[row] = (
        RawLine(description=change(old.description), amount=old.amount)
        if part
        else RawLine(description=old.description, amount=change(old.amount))
    )
    if part == 0 and rng.random() < 0.2:
        del lines[row]  # the whole row was missed
    return page.model_copy(update={"lines": tuple(lines)}), "line"


@pytest.mark.parametrize("reader", ["ocr", "llm"])
def test_never_silently_wrong(reader: str) -> None:
    rng = random.Random(7)  # noqa: S311
    outcomes: Counter[str] = Counter()
    wrong = []
    for claim_id in CLAIMS:
        truth_fraud, truth = decide(claim_id, extracted(claim_id, llm=llm_readings(claim_id)))
        for _ in range(MISTAKES_PER_CLAIM):
            ocr, llm = list(ocr_readings(claim_id)), llm_readings(claim_id)
            spot = rng.randrange(len(ocr))
            page = ocr[spot] if reader == "ocr" else llm[ocr[spot].page_id]
            spoiled, what = spoil(page, rng)
            if reader == "ocr":
                ocr[spot] = spoiled
            else:
                llm[page.page_id] = spoiled
            # The worst case for a second look: OCR makes the same mistake again.
            again = {p.page_id: p for p in ocr}
            found = extracted(claim_id, tuple(ocr), llm, again.__getitem__)
            fraud, result = decide(claim_id, found)
            same = (
                (result.decision, result.payable, result.billed, fraud.flags)
                == (truth.decision, truth.payable, truth.billed, truth_fraud.flags)
                and (fraud.admitted, fraud.discharged)
                == (truth_fraud.admitted, truth_fraud.discharged)
                and re.sub(r"\W", "", fraud.patient_name or "").lower()
                == re.sub(r"\W", "", truth_fraud.patient_name or "").lower()
            )
            falsely_accused = set(fraud.flags) - set(truth_fraud.flags)
            if same and not found.issues:
                outcomes["right"] += 1
            elif result.decision is Decision.QUERY and not falsely_accused:
                outcomes["officer"] += 1
            else:
                notes = [f.message for f in fraud.findings]
                wrong.append((claim_id, page.page_id, what, result.decision, notes))
    print(reader, dict(outcomes), len(wrong))
    assert wrong == [], "\n".join(map(str, wrong))
    assert outcomes["right"] > outcomes["officer"], "most single mistakes should settle themselves"
