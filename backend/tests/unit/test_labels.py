"""Layouts the pack does not have. The pack's own pages are in test_extraction_on_pack."""

import math

import pytest

from app.db.models import DocType
from app.extraction import labels
from app.extraction.ocr import Box, PageText, Word
from app.extraction.readings import PageReading


def page(
    rows: list[list[str]], tilt: float = 0, turns: int = 0, drop: float = 0, column: int = 1
) -> PageText:
    """Cells at fixed columns, 40 px apart, on a page that leans by `tilt` degrees.

    One column can be printed `drop` px lower than the rest.
    """
    words, angle = [], math.radians(tilt)
    line = 0
    for r, cells in enumerate(rows):
        for c, cell in enumerate(cells):
            for n, text in enumerate(cell.split()):
                x, y = 100.0 + 500 * c + 90 * n, 100.0 + 40 * r
                y += drop if c == column else 0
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
    backwards = [["Admitted:", "04/12/2026"], ["Discharged:", "01/12/2026"]]
    assert room(kind, rate, *backwards) == "Single Private @ 5000/day x 3", "from the rent"
    assert room(kind, ["Room Rate:", "4,900"], *backwards) == "Single Private", "not whole days"
    assert room(kind, rate, ["No. of Days:", "4"]) == "Single Private", "does not fit the rent"


def test_values_below_their_labels() -> None:
    text = page([["Patient Name", "Age", "Diagnosis"], ["Asha Rao", "40 Y", "Dengue fever"]])
    found = labels.read("p", text, DocType.DISCHARGE).fields
    assert {name: f.text for name, f in found.items()} == {
        "name": "Asha Rao",
        "age": "40 Y",
        "diagnosis": "Dengue fever",
    }


def test_qualified_diagnosis_above_its_value() -> None:
    text = page([["Consultant", "Principal Diagnosis"], ["Dr. S. Kulkarni", "Dengue fever"]])
    assert labels.read("p", text, DocType.DISCHARGE).fields["diagnosis"].text == "Dengue fever"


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


def field(name: str, kind: DocType, *cells: str) -> str | None:
    found = labels.read("p", page([["HOSPITAL"], list(cells), ["End"]]), kind).fields.get(name)
    return found.text if found else None


@pytest.mark.parametrize(
    ("name", "kind", "label", "value"),
    [
        ("diagnosis", DocType.DISCHARGE, "Diagnosis (Final)", "Dengue fever"),
        ("diagnosis", DocType.DISCHARGE, "Final Dx", "Dengue fever"),
        ("diagnosis", DocType.DISCHARGE, "Diag.", "Dengue fever"),
        ("diagnosis", DocType.DISCHARGE, "Diagnosed As", "Dengue fever"),
        ("name", DocType.DISCHARGE, "Patient's Full Name", "Asha Rao"),
        ("name", DocType.DISCHARGE, "Name of Inpatient", "Asha Rao"),
        ("admitted", DocType.DISCHARGE, "Date of Adm.", "01/05/2026"),
        ("discharged", DocType.DISCHARGE, "Date of Dis.", "03/05/2026"),
        ("admitted", DocType.BILL, "From", "01/05/2026"),
        ("discharged", DocType.BILL, "To", "03/05/2026"),
        ("admitted", DocType.BILL, "Check-in", "01/05/2026"),
        ("discharged", DocType.BILL, "Check-out", "03/05/2026"),
        ("bill_no", DocType.BILL, "Statement No", "TRU/70361"),
        ("bill_no", DocType.BILL, "Document No", "TRU/70361"),
    ],
)
@pytest.mark.parametrize("mark", ["", ":"])
def test_more_wordings_of_labels(
    name: str, kind: DocType, label: str, value: str, mark: str
) -> None:
    assert field(name, kind, label + mark, value) == value


def test_from_and_to_need_a_date() -> None:
    assert field("admitted", DocType.BILL, "From:", "Accounts department") is None
    assert field("discharged", DocType.BILL, "To:", "Asha Rao") is None


def test_the_final_diagnosis_counts_before_a_first_guess() -> None:
    def diagnosis(*rows: list[str]) -> str | None:
        found = labels.read("p", page([["X"], *rows, ["End"]]), DocType.DISCHARGE)
        assert "first_diagnosis" not in found.fields
        value = found.fields.get("diagnosis")
        return value.text if value else None

    guess, final = ["Provisional Diagnosis:", "Typhoid"], ["Final Diagnosis:", "Dengue fever"]
    assert diagnosis(guess, final) == "Dengue fever"
    assert diagnosis(final, guess) == "Dengue fever"
    assert diagnosis(guess) == "Typhoid"
    assert diagnosis(["Provisional / Final Diagnosis:", "Dengue fever"]) == "Dengue fever"


def plain_bill(*rows: list[str]) -> PageReading:
    return labels.read("p", page([["Particulars", "Amount"], *rows]), DocType.BILL)


def plain_total(*rows: list[str]) -> str | None:
    found = plain_bill(*rows).fields.get("printed_total")
    return found.text if found else None


def test_wordings_of_the_total() -> None:
    for wording in ("Total Invoice Value", "Invoice Total", "Nett Amount", "TOT. AMT.", "Net Amt"):
        assert plain_total(["Room rent", "5,000"], ["Pharmacy", "900"], [wording, "7,900"]) == (
            "7,900"
        ), wording


def test_a_total_in_unknown_words_is_known_by_its_sum() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    found = plain_bill(*lines, ["Sum of the above", "5,900"], ["Paid by card", "5,900"])
    assert len(found.lines) == 2
    assert found.fields["printed_total"].text == "5,900"
    # One that does not fit stays a line nobody knows, so an officer looks.
    found = plain_bill(*lines, ["Sum of the above", "7,900"])
    assert len(found.lines) == 3
    assert "printed_total" not in found.fields
    # A known item, or a line after only one other, is never taken for the total.
    assert len(plain_bill(*lines, ["Consumables", "5,900"], ["Total", "11,800"]).lines) == 3
    assert len(plain_bill(["Room rent", "900"], ["Ward boy", "900"], ["Total", "1,800"]).lines) == 2


def test_an_altered_total_is_not_hidden_by_the_real_sum_near_it() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    assert plain_total(*lines, ["All of it", "5,900"], ["Total Payable", "7,900"]) == "7,900"
    ends = [["Gross Total", "7,900"], ["Less Advance", "2,000"], ["Balance Due", "5,900"]]
    assert plain_total(*lines, *ends) == "7,900", "the balance is the real sum by chance"
    assert plain_total(*lines, ["Total Payable", "7,900"], ["All of it", "5,900"]) == "7,900"


def test_a_real_discount_still_leaves_only_the_figure_before_it() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    ends = [["Gross", "5,900"], ["Trust Concession", "400"], ["Nett Amount", "5,500"]]
    found = plain_bill(*lines, *ends)
    assert len(found.lines) == 2
    assert found.fields["printed_total"].text == "5,900"


def test_rows_after_the_sum_are_not_charges() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    total = ["Sum of the above", "5,900"]
    found = plain_bill(*lines, total, ["Amount Got", "5,900"], ["Thank you", "0"])
    assert (len(found.lines), found.fields["printed_total"].text) == (2, "5,900")
    # Another figure under the sum may be the real, altered total: not a charge, not a total.
    found = plain_bill(*lines, total, ["Final figure", "7,900"])
    assert len(found.lines) == 2
    assert "printed_total" not in found.fields
    # A known charge under it is one, so the figure above was not the total.
    found = plain_bill(*lines, total, ["Consumables", "100"])
    assert "printed_total" not in found.fields or len(found.lines) == 3


def test_an_altered_total_in_partly_unknown_words() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    for wording in ("Sum Total", "Total Billed Amount", "Total Charges Incurred"):
        found = plain_bill(*lines, [wording, "7,900"], ["Thank you", ""])
        assert (len(found.lines), found.fields["printed_total"].text) == (2, "7,900"), wording
    # Not when charges follow: then it is a charge with "total" in its name.
    found = plain_bill(["Total parenteral nutrition", "700"], *lines, ["Total", "6,600"])
    assert (len(found.lines), found.fields["printed_total"].text) == (3, "6,600")


@pytest.mark.parametrize("drop", [-18.0, 0.0, 18.0])
def test_amounts_printed_a_little_lower_or_higher_than_their_names(drop: float) -> None:
    bill = [["Item", "Amt"], ["Room rent", "5,000"], ["Pharmacy", "900"], ["Total", "5,900"]]
    found = labels.read("p", page(bill, drop=drop), DocType.BILL)
    assert [(x.description.text, x.amount.text) for x in found.lines] == [
        ("Room rent", "5,000"),
        ("Pharmacy", "900"),
    ]
    assert found.fields["printed_total"].text == "5,900"


def test_a_known_item_without_its_amount_is_never_dropped() -> None:
    """Otherwise the lines do not add up and an honest bill looks altered."""
    rows = [["X"], ["Room rent", "5,000"], ["Pharmacy"], ["Consumables", "100"], ["Total", "6,000"]]
    for end in (5, 4):  # with and without a total
        found = labels.read("p", page(rows[:end]), DocType.BILL)
        assert [x.description.text for x in found.lines] == ["Room rent", "Pharmacy", "Consumables"]


@pytest.mark.parametrize(
    ("first", "last"),
    [
        ("In Date", "Out Date"),
        ("Date of Hospitalisation", "Date of Discharge"),
        ("D.O.Adm", "D.O.Dis"),
        ("D.0.ADM", "D.0.DIS"),
        ("Adm. on (date)", "Disch. on (date)"),
    ],
)
def test_dates_by_part_of_their_label(first: str, last: str) -> None:
    beside = [["X"], [f"{first}:", "01/05/2026 10:30"], [f"{last}:", "03/05/2026 11:00"]]
    below = [["X"], ["Age", first, last], ["40 Y", "01/05/2026", "03/05/2026"]]
    for rows in (beside, below):
        found = labels.read("p", page(rows), DocType.DISCHARGE).fields
        assert found["admitted"].text.startswith("01/05/2026")
        assert found["discharged"].text.startswith("03/05/2026")


def test_a_row_of_labels_with_unusual_dates() -> None:
    rows = [["X"], ["Patient Details", "Age/Sex", "In Date", "Out Date"]]
    rows += [["Asha Rao", "40 Y", "01/05/2026", "03/05/2026"]]
    found = labels.read("p", page(rows), DocType.DISCHARGE).fields
    assert (found["name"].text, found["age"].text) == ("Asha Rao", "40 Y")


def test_a_dash_without_a_space() -> None:
    found = labels.read("p", page([["Patient - Asha Rao", "Age/Sex-41Y/F"]]), DocType.DISCHARGE)
    assert {k: v.text for k, v in found.fields.items()} == {"name": "Asha Rao", "age": "41Y/F"}


@pytest.mark.parametrize(
    ("name", "doc", "label", "value"),
    [
        ("bill_no", DocType.BILL, "Bill Ref. No:", "RAI/68647"),
        ("diagnosis", DocType.DISCHARGE, "Diagnosed With:", "Dengue fever"),
        ("diagnosis", DocType.DISCHARGE, "Nature of Illness:", "Dengue fever"),
        ("name", DocType.DISCHARGE, "Beneficiary Name:", "Asha Rao"),
        ("admitted", DocType.DISCHARGE, "Stay From:", "31-Jan-26"),
        ("discharged", DocType.DISCHARGE, "Stay Upto:", "03-Feb-26"),
    ],
)
def test_labels_seen_in_the_last_round(name: str, doc: DocType, label: str, value: str) -> None:
    assert field(name, doc, label, value) == value


def test_a_known_item_is_found_beside_part_of_a_date() -> None:
    found = plain_bill(["January", "Bed charges", "5,000"], ["Pharmacy", "900"], ["Total", "5,900"])
    assert [x.description.text for x in found.lines] == ["Bed charges", "Pharmacy"]


def test_altered_totals_in_two_more_wordings() -> None:
    lines = [["Room rent", "5,000"], ["Pharmacy", "900"]]
    assert plain_total(*lines, ["Aggregate Amount", "7,900"]) == "7,900"
    assert plain_total(*lines, ["Taxable Value", "7,900"], ["Invoice Total", "7,900"]) == "7,900"


@pytest.mark.parametrize("heading", [["Particulars", "Amount"], ["Sr", "Head", "Net"]])
@pytest.mark.parametrize("lost", ["Room rent", "Pharmacy", "5,000", "900", "rent"])
def test_a_row_that_lost_its_name_or_amount_is_kept(heading: list[str], lost: str) -> None:
    """Otherwise the rest does not add up to the total, and an honest bill looks altered."""
    rows = [["Room rent", "5,000"], ["Pharmacy", "900"], ["Gloves", "100"], ["Total", "6,000"]]
    rows = [[cell.replace(lost, "").strip() for cell in row] for row in rows]
    text = page([["X"], heading, *rows])
    found = labels.read("p", text, DocType.BILL)
    assert len(found.lines) == 3
    assert found.fields["printed_total"].text == "6,000"


def test_room_details_above_the_table_are_not_charges() -> None:
    rows = [["X"], ["Bed Class", ": ICU"], ["Bed Charge / Day", ": 5,000"], ["Sr", "Head", "Net"]]
    rows += [["Room rent", "5,000"], ["Pharmacy", "900"], ["Total", "5,900"]]
    assert len(labels.read("p", page(rows), DocType.BILL).lines) == 2


def test_a_label_is_never_a_value() -> None:
    rows = [["X"], ["Patient", "Asha Rao", "Age/Sex"]]
    rows += [["Policy No", "STH2405317", "Admitted On", "22/10/2026"]]
    found = labels.read("p", page(rows), DocType.BILL).fields
    assert found["name"].text == "Asha Rao"
    assert "age" not in found or not found["age"].text


def test_other_dates_are_not_the_stay() -> None:
    rows = [["X"], ["Date of Birth:", "01/05/1980"], ["Seen in OPD:", "01/05/2026"]]
    rows += [["Disease since:", "03/05/2026"], ["Next visit after discharge on", "09/05/2026"]]
    found = labels.read("p", page(rows), DocType.DISCHARGE).fields
    assert not {"admitted", "discharged"} & found.keys()


def test_a_room_is_known_by_its_form() -> None:
    assert field("room", DocType.BILL, "Stay:", "ICU @ Rs 14,000/day x 4") == (
        "ICU @ Rs 14,000/day x 4"
    )


def test_a_line_without_text_is_passed_over() -> None:
    blank = [Word("", Box(100, 100, 180, 120), 0.9, 0)]
    dated = [Word("12-10-2026", Box(100, 140, 260, 160), 0.9, 1)]
    found = labels.read("p", PageText((*blank, *dated), 0, 0.0), DocType.DISCHARGE)
    assert not found.fields
