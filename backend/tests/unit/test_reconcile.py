"""What happens when the two readers differ. CLM001 has a bill, summary, card, rx and lab report."""

from typing import Any

import pytest

from app.db.models import Confidence, DocType
from app.domain.models import Category, Decision, FraudFlag
from app.extraction.ocr import Box
from app.extraction.readings import Found, PageReading, RawLine
from app.extraction.reconcile import Extraction, Value
from tests.claims import CLAIMS, decide, extracted, line, llm_readings, ocr_readings, page_of

CLAIM = "CLM001"
BILL, SUMMARY = page_of(CLAIM, "bill"), page_of(CLAIM, "discharge")


def edit(page: PageReading, **fields: str | None) -> PageReading:
    changed = dict(page.fields)
    for name, text in fields.items():
        if text is None:
            changed.pop(name, None)
        else:
            old = changed.get(name, Found(text=""))
            changed[name] = old.model_copy(update={"text": text})
    return page.model_copy(update={"fields": changed})


def edit_line(page: PageReading, number: int, amount: str) -> PageReading:
    lines = list(page.lines)
    cell = lines[number].amount.model_copy(update={"text": amount})
    lines[number] = RawLine(description=lines[number].description, amount=cell)
    return page.model_copy(update={"lines": tuple(lines)})


def ocr_with(page_id: str, change: Any) -> tuple[PageReading, ...]:
    return tuple(change(p) if p.page_id == page_id else p for p in ocr_readings(CLAIM))


def llm_with(page_id: str, change: Any, claim_id: str = CLAIM) -> dict[str, PageReading]:
    pages = llm_readings(claim_id)
    return pages | {page_id: change(pages[page_id])}


def value(found: Extraction, page_id: str, name: str) -> Value:
    (match,) = [v for v in found.values if v.page_id == page_id and v.name == name]
    return match


def codes(found: Extraction) -> set[str]:
    return {issue.code for issue in found.issues}


# Fields


def test_another_page_settles_a_misread_date() -> None:
    ocr = ocr_with(BILL, lambda p: edit(p, admitted="2026-11-27"))
    ocr_sees = {p.page_id: p for p in ocr_readings(CLAIM)}
    found = extracted(CLAIM, ocr, llm_readings(CLAIM), ocr_sees.__getitem__)
    settled = value(found, BILL, "admission_date")
    assert (str(settled.value), settled.confidence) == ("2026-11-21", Confidence.MEDIUM)
    assert settled.box is None, "OCR's box was around a different reading"
    assert found.issues == ()

    llm = llm_with(BILL, lambda p: edit(p, admitted="2026-11-27"))
    settled = value(extracted(CLAIM, None, llm), BILL, "admission_date")
    assert (str(settled.value), settled.method) == ("2026-11-21", "ocr+other page")
    assert settled.box is not None


def test_a_second_look_can_side_with_the_llm() -> None:
    ocr = ocr_with(SUMMARY, lambda p: edit(p, diagnosis="Dengae fever"))
    ocr_sees = {p.page_id: p for p in ocr_readings(CLAIM)}
    found = extracted(CLAIM, ocr, llm_readings(CLAIM), ocr_sees.__getitem__)
    assert (found.diagnosis, found.issues) == ("Dengue fever", ())


def test_nothing_settles_it_so_an_officer_looks() -> None:
    llm = llm_with(SUMMARY, lambda p: edit(p, diagnosis="Typhoid fever"))
    found = extracted(CLAIM, None, llm)
    assert value(found, SUMMARY, "diagnosis").confidence is Confidence.LOW
    assert codes(found) == {"diagnosis_unclear"}
    assert decide(CLAIM, found)[1].decision is Decision.QUERY


@pytest.mark.parametrize("claim_id", ["CLM016", "CLM023"])
def test_the_llm_cannot_correct_a_tampered_date_or_name(claim_id: str) -> None:
    """It returns the value that fits the other pages, but OCR reads the odd one twice."""
    pages = llm_readings(claim_id)
    bill, summary = page_of(claim_id, "bill"), page_of(claim_id, "discharge")
    card = page_of(claim_id, "id")
    fields = CLAIMS[claim_id]["bill"], CLAIMS[claim_id]["discharge"]
    assert decide(claim_id, extracted(claim_id))[0].flags, "caught by OCR alone"
    if claim_id == "CLM016":
        admitted = fields[0]["admitted"]
        for page in (bill, summary):
            pages[page] = edit(pages[page], discharged=admitted)
    else:
        name = pages[card].fields["name"].text
        for page in (bill, summary):
            pages[page] = edit(pages[page], name=name)
    _, result = decide(claim_id, extracted(claim_id, None, pages))
    assert result.decision is Decision.QUERY


def test_only_one_reader_has_it() -> None:
    ocr = ocr_with(SUMMARY, lambda p: edit(p, diagnosis=None))
    got = value(extracted(CLAIM, ocr, llm_readings(CLAIM)), SUMMARY, "diagnosis")
    assert (got.value, got.confidence, got.method, got.box) == (
        "Dengue fever",
        Confidence.MEDIUM,
        "llm",
        None,
    )
    got = value(extracted(CLAIM), SUMMARY, "diagnosis")
    assert (got.confidence, got.method) == (Confidence.MEDIUM, "ocr")


def test_faint_print_read_by_ocr_alone_is_low() -> None:
    def faint(page: PageReading) -> PageReading:
        cell = page.fields["diagnosis"].model_copy(update={"confidence": 0.6})
        return page.model_copy(update={"fields": page.fields | {"diagnosis": cell}})

    assert codes(extracted(CLAIM, ocr_with(SUMMARY, faint))) == {"diagnosis_unclear"}


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("name", "patient_name_unclear"),
        ("admitted", "admission_date_unclear"),
        ("discharged", "discharge_date_unclear"),
        ("diagnosis", "diagnosis_unclear"),
    ],
)
def test_missing_everywhere(name: str, code: str) -> None:
    pages = tuple(edit(p, **{name: None}) for p in ocr_readings(CLAIM))
    assert code in codes(extracted(CLAIM, pages))


def test_wrong_policy_number_on_the_documents() -> None:
    pages = tuple(
        edit(p, policy_number="STH2400999") if "policy_number" in p.fields else p
        for p in ocr_readings(CLAIM)
    )
    assert codes(extracted(CLAIM, pages)) == {"policy_number_differs"}


# Bills


def money(found: Extraction) -> tuple[int, int | None, Confidence]:
    (bill,) = found.bills
    total = None if bill.printed_total is None else int(bill.printed_total)
    return int(bill.line_total), total, bill.confidence


def test_the_reading_that_adds_up_wins() -> None:
    llm = llm_with(BILL, lambda p: edit_line(p, 0, "80,000.00"))
    assert money(extracted(CLAIM, None, llm)) == (51950, 51950, Confidence.MEDIUM)

    ocr = ocr_with(BILL, lambda p: edit_line(p, 0, "80,000.00"))
    assert money(extracted(CLAIM, ocr, llm_readings(CLAIM))) == (51950, 51950, Confidence.MEDIUM)


def test_each_reader_has_a_different_mistake() -> None:
    ocr = ocr_with(BILL, lambda p: edit_line(p, 0, "80,000.00"))
    llm = llm_with(BILL, lambda p: edit_line(p, 3, "6,300.00"))
    assert money(extracted(CLAIM, ocr, llm)) == (51950, 51950, Confidence.MEDIUM)


def test_two_ways_to_add_up_settle_nothing() -> None:
    """Swapped mistakes: 30,000 or 30,100 with 4,800 or 4,700 reach the same total twice."""
    ocr = ocr_with(BILL, lambda p: edit_line(edit_line(p, 0, "30,100.00"), 1, "4,700.00"))
    found = extracted(CLAIM, ocr, llm_readings(CLAIM))
    assert money(found)[2] is Confidence.LOW
    assert codes(found) == {"low_confidence_lines"}


@pytest.mark.parametrize("claim_id", ["CLM008", "CLM041"])
def test_the_llm_cannot_hide_a_tampered_total(claim_id: str) -> None:
    lines = sum(row["amount"] for row in CLAIMS[claim_id]["bill"]["lines"])
    bill = page_of(claim_id, "bill")
    llm = llm_with(bill, lambda p: edit(p, printed_total=f"{lines}.00"), claim_id)
    found = extracted(claim_id, None, llm)
    assert codes(found) == {"low_confidence_lines"}
    assert decide(claim_id, found)[1].decision is Decision.QUERY


def test_a_misread_total_is_a_doubt_not_an_accusation() -> None:
    """OCR alone, and its two looks differ."""
    ocr = ocr_with(BILL, lambda p: edit(p, printed_total="57,950.00"))
    blank = PageReading(page_id=BILL)
    found = extracted(CLAIM, ocr, None, lambda _: blank)
    fraud, result = decide(CLAIM, found)
    assert fraud.flags == ()
    assert result.decision is Decision.QUERY

    same = {p.page_id: p for p in ocr}
    fraud, _ = decide(CLAIM, extracted(CLAIM, ocr, None, same.__getitem__))
    assert fraud.flags == (FraudFlag.TOTAL_MISMATCH,)


def test_a_row_without_an_amount_is_never_dropped_silently() -> None:
    ocr = ocr_with(BILL, lambda p: edit_line(p, 3, ""))
    assert codes(extracted(CLAIM, ocr)) == {"low_confidence_lines"} or money(
        extracted(CLAIM, ocr)
    ) == (51950, 51950, Confidence.MEDIUM)
    same = {p.page_id: p for p in ocr}
    found = extracted(CLAIM, ocr, None, same.__getitem__)
    assert codes(found) == {"low_confidence_lines"}


def test_two_different_bills_are_added_and_reported() -> None:
    page = next(p for p in ocr_readings(CLAIM) if p.page_id == BILL)
    small = PageReading(
        page_id="second",
        doc_type=DocType.BILL,
        fields=edit(page, bill_no="APO/2026/99999", printed_total="700.00", room=None).fields,
        lines=(line("Pharmacy", "700.00"),),
    )
    found = extracted(CLAIM, (*ocr_readings(CLAIM), small))
    assert found.total_billed == 52650
    assert codes(found) == {"several_bills"}


def test_copies_of_one_bill_that_differ() -> None:
    page = next(p for p in ocr_readings(CLAIM) if p.page_id == BILL)
    other = edit_line(edit(page, printed_total="51,850.00"), 0, "29,900.00")
    other = other.model_copy(update={"page_id": "copy"})
    found = extracted(CLAIM, (*ocr_readings(CLAIM), other))
    assert len(found.bills) == 1
    assert codes(found) == {"bill_copies_differ"}


def test_no_bill() -> None:
    found = extracted(CLAIM, tuple(p for p in ocr_readings(CLAIM) if p.page_id != BILL))
    assert codes(found) == {"bill_missing"}
    assert found.total_billed is None


def test_two_rooms_and_both_eyes() -> None:
    def two_rooms(page: PageReading) -> PageReading:
        text = "ICU @ Rs 9,000/day x 2; Single room @ Rs 5,000/day x 4"
        lines = (line("ICU charges", "18,000.00"), line("Room rent", "20,000.00"))
        rest = page.lines[1:]
        changed = edit(page, room=text, printed_total="59,950.00")
        return changed.model_copy(update={"lines": lines + rest})

    ocr = ocr_with(BILL, two_rooms)
    found = extracted(CLAIM, ocr)
    assert [r.days for r in found.rooms] == [2, 4]
    assert [x.room for x in found.lines if x.category is Category.ROOM_RENT] == [0, 1]
    assert found.eyes == 1
    ocr = ocr_with(SUMMARY, lambda p: edit(p, procedure="Bilateral phacoemulsification"))
    assert extracted(CLAIM, ocr).eyes == 2


def test_box_of_a_line_is_the_amount_ocr_found() -> None:
    found = extracted(CLAIM, None, llm_readings(CLAIM))
    assert all(isinstance(x.box, Box) for b in found.bills for x in b.lines)


def test_a_faint_room_rate_is_fine_if_it_gives_the_printed_rent() -> None:
    def faint(rate: str) -> Any:
        def change(page: PageReading) -> PageReading:
            text = f"Single room @ Rs {rate}/day x 6"
            cell = page.fields["room"].model_copy(update={"text": text, "confidence": 0.5})
            return page.model_copy(update={"fields": page.fields | {"room": cell}})

        return change

    assert codes(extracted(CLAIM, ocr_with(BILL, faint("5,000")))) == set()
    assert codes(extracted(CLAIM, ocr_with(BILL, faint("6,000")))) == {"low_confidence_room"}


def test_the_llm_cannot_correct_a_date_that_ocr_reads_twice() -> None:
    """Even when the other pages support the LLM, the page itself may have been altered."""
    ocr = ocr_with(SUMMARY, lambda p: edit(p, admitted="2026-11-27"))
    same = {p.page_id: p for p in ocr}
    found = extracted(CLAIM, ocr, llm_readings(CLAIM), same.__getitem__)
    kept = value(found, SUMMARY, "admission_date")
    assert (str(kept.value), kept.confidence) == ("2026-11-27", Confidence.LOW)


def test_handwriting_supports_neither_reading() -> None:
    script = page_of(CLAIM, "rx")
    ocr = tuple(
        edit(p, name="Geeta Memon") for p in ocr_readings(CLAIM) if p.page_id in (BILL, script)
    )
    llm = {BILL: llm_readings(CLAIM)[BILL]}
    found = extracted(CLAIM, ocr, llm, lambda _: PageReading(page_id=BILL))
    assert value(found, BILL, "patient_name").confidence is Confidence.LOW


def test_two_mixes_that_add_up_settle_nothing() -> None:
    """Neither reading adds up, and the first two lines can be mixed in two ways that do."""
    amounts = [row["amount"] for row in CLAIMS[CLAIM]["bill"]["lines"]]

    def ocr_mistakes(page: PageReading) -> PageReading:
        for number, change in ((0, 100), (1, -100), (2, 50)):
            page = edit_line(page, number, f"{amounts[number] + change}.00")
        return page

    llm = llm_with(BILL, lambda p: edit_line(p, 3, f"{amounts[3] + 70}.00"))
    found = extracted(CLAIM, ocr_with(BILL, ocr_mistakes), llm)
    assert codes(found) == {"low_confidence_lines"}


def test_two_rooms_that_cost_the_same_are_told_apart_by_name() -> None:
    def two_rooms(page: PageReading) -> PageReading:
        text = "ICU @ Rs 9,000/day x 2; Single room @ Rs 6,000/day x 3"
        lines = (line("Room rent", "18,000.00"), line("ICU charges", "18,000.00"))
        changed = edit(page, room=text, printed_total="36,000.00")
        return changed.model_copy(update={"lines": lines})

    found = extracted(CLAIM, ocr_with(BILL, two_rooms))
    assert [x.room for x in found.lines] == [1, 0]
