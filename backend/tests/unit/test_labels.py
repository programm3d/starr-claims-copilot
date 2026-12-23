"""Layouts the pack does not have. The pack's own pages are in test_extraction_on_pack."""

import math

from app.db.models import DocType
from app.extraction import labels
from app.extraction.ocr import Box, PageText, Word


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
    text = page([[c for c in row if c] for row in BILL])
    found = labels.read("p", text, DocType.BILL)
    assert {name: f.text for name, f in found.fields.items()} == {
        "bill_no": "77/A",
        "name": "Asha Rao",
        "age": "40 / F",
        "admitted": "01/12/2026",
        "printed_total": "11,500.50",
    }
    assert rows(text) == [("1. Room rent", "10,000"), ("2. Pharmacy", "Rs. 1,500.50")]


def test_leaning_and_turned_pages_keep_their_rows() -> None:
    plain = page([[c for c in row if c] for row in BILL])
    for tilt in (-9, 9):
        for turns in range(4):
            leaning = page([[c for c in row if c] for row in BILL], tilt, turns)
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
