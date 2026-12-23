"""Layouts the pack does not have. The pack's own pages are in test_extraction_on_pack."""

import math

from app.db.models import DocType
from app.extraction import labels
from app.extraction.ocr import Box, PageText, Word
from app.extraction.readings import PageReading


def page(rows: list[list[str]], tilt: float = 0, turns: int = 0) -> PageText:
    """Cells at fixed columns, 40 px apart, on a page that leans by `tilt` degrees."""
    words, angle = [], math.radians(tilt)
    line = 0
    for r, cells in enumerate(rows):
        for c, cell in enumerate(cells):
            for n, text in enumerate(cell.split()):
                x, y = 100.0 + 500 * c + 90 * n, 100.0 + 40 * r
                # From the level page back to the leaning one.
                x, y = (
                    x * math.cos(angle) - y * math.sin(angle),
                    x * math.sin(angle) + y * math.cos(angle),
                )
                half_width, half_height = 40, 16
                for _ in range(turns):
                    x, y = -y, x
                    half_width, half_height = half_height, half_width
                box = Box(
                    round(x - half_width),
                    round(y - half_height),
                    round(x + half_width),
                    round(y + half_height),
                )
                words.append(Word(text, box, 0.99, line))
            line += 1
    return PageText(tuple(words), turns, tilt)


BILL = [
    ["TAX INVOICE"],
    ["Invoice No.:", "77/A"],
    ["Patient Name: Asha Rao Age/Sex: 40 / F"],
    ["Date of Admission", "01/12/2026"],
    ["Particulars", "Qty", "Amount"],
    ["1. Room rent", "2", "10,000"],
    ["2. Pharmacy", "", "Rs. 1,500.50"],
    ["Sub Total", "", "11,500.50"],
    ["Grand Total", "", "11,500.50"],
    ["Paid by card", "", "11,500.50"],
]


def rows(text: PageText) -> list[tuple[str, str]]:
    found = labels.read("p", text, DocType.BILL)
    return [(x.description.text, x.amount.text) for x in found.lines]


def test_other_wording_and_layout() -> None:
    text = page(BILL)
    found = labels.read("p", text, DocType.BILL)
    assert {name: f.text for name, f in found.fields.items()} == {
        "bill_no": "77/A",
        "name": "Asha Rao",
        "age": "40 / F",
        "admitted": "01/12/2026",
        "printed_total": "11,500.50",
    }
    assert rows(text) == [("Room rent", "10,000"), ("Pharmacy", "Rs. 1,500.50")]


def test_leaning_and_turned_pages_keep_their_rows() -> None:
    plain = page(BILL)
    for tilt in (-9, 9):
        for turns in range(4):
            leaning = page(BILL, tilt, turns)
            assert rows(leaning) == rows(plain), (tilt, turns)


def test_a_row_whose_amount_was_missed_is_kept() -> None:
    text = page([["Particulars", "Amount"], ["Room rent"], ["Total", "500"]])
    assert rows(text) == [("Room rent", "")]


def test_no_total_and_no_table() -> None:
    assert rows(page([["Particulars", "Amount"], ["Room rent", "500"], ["Thank you"]])) == [
        ("Room rent", "500")
    ]
    assert rows(page([["Final bill"]])) == []
    assert labels.read("p", PageText((), 0, 0), DocType.BILL).fields == {}


def test_only_fields_of_that_page_type() -> None:
    text = page([["Name:", "Asha Rao"], ["Diagnosis:", "Fever"]])
    assert labels.read("p", text, DocType.DISCHARGE).fields.keys() == {"name", "diagnosis"}
    assert labels.read("p", text, DocType.ID).fields.keys() == {"name"}
    assert labels.read("p", text, None).fields == {}


def test_box_covers_the_value_only() -> None:
    found = labels.read("p", page([["Name: Asha Rao"]]), DocType.DISCHARGE).fields["name"]
    assert found.box == Box(150, 84, 320, 116)


def bill(*rows: list[str]) -> PageReading:
    table = [["Description", "Qty", "Rate", "Amount"], ["Room rent", "2", "5,000", "10,000"]]
    return labels.read("p", page([*table, *rows]), DocType.BILL)


def printed_total(*rows: list[str]) -> str | None:
    found = bill(*rows).fields.get("printed_total")
    return found.text if found else None


def test_total_is_the_figure_before_discounts_taxes_and_advances() -> None:
    """Otherwise an ordinary discount would look like a tampered total."""
    assert printed_total(["Total", "", "", "10,000"], ["Less Advance", "", "", "4,000"]) == "10,000"
    gross = ["Gross Amount", "", "", "10,000"]
    assert printed_total(gross, ["Discount", "", "", "500"], ["Net Payable", "", "", "9,500"]) == (
        "10,000"
    )
    assert printed_total(gross, ["CGST", "", "", "90"], ["Grand Total", "", "", "10,090"]) == (
        "10,000"
    )
    # Not known: the claim goes to an officer.
    assert printed_total(["Discount", "", "", "500"], ["Net Payable", "", "", "9,500"]) is None
    none = ["Discount", "", "", "0.00"]
    assert printed_total(none, ["Net Payable", "", "", "10,000"]) == "10,000"


def test_a_missed_amount_is_not_replaced_by_the_rate() -> None:
    found = bill(
        ["Pharmacy", "1", "900", "900"], ["Gloves", "1", "250"], ["Total", "", "", "11,150"]
    )
    assert [x.amount.text for x in found.lines] == ["10,000", "900", ""]


def test_room_printed_in_parts() -> None:
    def room(*rows: list[str]) -> str:
        table = [["Service", "Charges"], ["Room rent", "15,000"], ["Total", "15,000"]]
        return labels.read("p", page([*rows, *table]), DocType.BILL).fields["room"].text

    kind, rate = ["Room Type:", "Single Private"], ["Room Rate:", "5,000"]
    assert room(kind, rate, ["No. of Days:", "3"]) == "Single Private @ 5000/day x 3"
    dates = [["Admitted:", "01/12/2026"], ["Discharged:", "04/12/2026"]]
    assert room(kind, rate, *dates) == "Single Private @ 5000/day x 3"
    assert room(kind, rate) == "Single Private", "days unknown"
    assert room(kind, rate, ["No. of Days:", "4"]) == "Single Private", "does not fit the rent"


def test_values_below_their_labels() -> None:
    text = page([["Patient Name", "Age", "Diagnosis"], ["Asha Rao", "40 Y", "Dengue fever"]])
    found = labels.read("p", text, DocType.DISCHARGE).fields
    assert {name: f.text for name, f in found.items()} == {
        "name": "Asha Rao",
        "age": "40 Y",
        "diagnosis": "Dengue fever",
    }


def test_dates_and_diagnosis_in_sentences() -> None:
    text = page(
        [
            ["The patient was admitted on 1 December 2026 with fever and was"],
            ["diagnosed with Dengue fever and was discharged on 4 December 2026."],
        ]
    )
    found = labels.read("p", text, DocType.DISCHARGE).fields
    assert found["admitted"].text == "1 December 2026"
    assert found["discharged"].text == "4 December 2026"
    assert found["diagnosis"].text == "Dengue fever"
    assert found["diagnosis"].box is not None


def test_other_peoples_names_are_not_the_patient() -> None:
    text = page([["Father's Name:", "S Kulkarni"], ["Patient Name:", "Asha Rao"]])
    assert labels.read("p", text, DocType.DISCHARGE).fields["name"].text == "Asha Rao"
