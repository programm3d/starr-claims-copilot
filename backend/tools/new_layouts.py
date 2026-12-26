"""Draws claims in layouts the pack does not have, to test the reader on documents it was not
written for. Every name, number and hospital is made up.

    python -m tools.new_layouts A --fonts /fonts --images /out

Set A was used to improve the reader. Set B was written at the same time, before any
improvement, and kept aside to check that the improvements hold for other layouts too.
Set C came later, to compare OCR alone with OCR and the LLM. The reader was not changed for it.
Set D has day-care claims of 2027 for the change request, in layouts of the other sets.
Set E came last, for the evals: new layouts, other item names, and every kind of fraud. It was
scored once, on 26 Dec, before any change to the reader. Then the reader was improved with it.
Set F was drawn after those improvements and scored once. It showed more, which was then fixed.
Set G was drawn after that and scored once. It then gave a last round of small fixes.
Saves the OCR words and the true values to fixtures/new_layouts_<set>.json.gz.
"""

import argparse
import gzip
import io
import json
import random
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).parents[2]
CLAIMS_PER_LAYOUT = 6
WIDTH, HEIGHT = 1654, 2339

type Pairs = list[tuple[str, str]]


@dataclass(frozen=True)
class Layout:
    name: str
    font: str = "arial"
    size: int = 26
    bill_title: str = "FINAL BILL"
    summary_title: str = "DISCHARGE SUMMARY"
    card_title: str = "HEALTH INSURANCE CARD"
    date: str = "%d/%m/%Y"
    pairs: str = "inline"
    """inline `Label: value`, column `Label  : value`, bare `Label  value`, above, dash"""
    across: int = 2
    labels: dict[str, str] = field(default_factory=dict)
    columns: tuple[str, ...] = ("no", "item", "amount")
    heads: dict[str, str] = field(default_factory=dict)
    money: str = "{}.00"
    total: str = "Total"
    before_total: tuple[str, ...] = ()
    after_total: tuple[str, ...] = ()
    room: str = "at"
    """at `Single room @ Rs 5,000/day x 6`, fields (type, rate and days apart), table (qty, rate)"""
    grid: bool = False
    story: bool = False
    """The summary gives dates and diagnosis in sentences."""
    caps: bool = False
    title_name: str = ""
    care: str | None = None
    """Not None: day-care claims. How the summary says so; empty if only the dates show it."""
    every_fraud: bool = False
    """Also a summary of someone else, and a bill that was sent before."""
    items: dict[str, str] = field(default_factory=dict)
    """What this hospital calls an item."""
    hospital: str = "Sahyadri Arogya Hospital"
    address: str = "14 Lake Road, Nashik 422001   Ph 0253 555 0142"


LABELS = {
    "name": "Patient Name",
    "age": "Age/Sex",
    "policy": "Policy No",
    "admitted": "Date of Admission",
    "discharged": "Date of Discharge",
    "bill_no": "Bill No",
    "bill_date": "Bill Date",
    "room": "Room",
    "room_rate": "Room Rate",
    "room_days": "No. of Days",
    "diagnosis": "Diagnosis",
    "procedure": "Procedure",
    "doctor": "Consultant",
    "member": "Member Name",
    "dob": "Date of Birth",
    "plan": "Plan",
    "si": "Sum Insured",
}
HEADS = {
    "no": "S.No",
    "date": "Date",
    "code": "Code",
    "item": "Particulars",
    "qty": "Qty",
    "rate": "Rate",
    "amount": "Amount (Rs)",
}

SETS: dict[str, tuple[Layout, ...]] = {
    "A": (
        Layout("plain", labels={"admitted": "DOA", "discharged": "DOD", "name": "Name of Patient"}),
        Layout(
            "ledger",
            font="times",
            pairs="column",
            columns=("no", "item", "qty", "rate", "amount"),
            room="table",
            heads={"item": "Description of Services", "amount": "Net Amount"},
            total="Gross Total",
            after_total=("Less Advance Paid|10,000.00", "Balance Due|{less}"),
            grid=True,
            date="%d-%b-%Y",
        ),
        Layout(
            "bare form",
            pairs="bare",
            grid=True,
            bill_title="INPATIENT FINAL INVOICE",
            labels={"admitted": "Admitted On", "discharged": "Discharged On", "name": "Patient"},
            room="fields",
            columns=("item", "amount"),
            heads={"item": "Service", "amount": "Charges"},
            total="Total Bill Amount",
            title_name="Mrs. ",
        ),
        Layout(
            "label above",
            font="calibri",
            size=30,
            pairs="above",
            across=3,
            money="₹{}",
            total="Amount Payable",
            before_total=("Sub Total|{}", "Discount|0"),
            labels={"admitted": "Admission Date", "discharged": "Discharge Date"},
            room="fields",
            date="%d %b %Y",
        ),
        Layout(
            "dated rows",
            font="cour",
            size=23,
            columns=("date", "item", "code", "qty", "rate", "amount"),
            heads={"item": "ITEM", "code": "HSN", "amount": "AMOUNT"},
            room="table",
            caps=True,
            total="GRAND TOTAL",
            date="%d.%m.%Y",
            across=1,
            labels={
                "name": "Pt. Name",
                "discharged": "Dt of Discharge",
                "admitted": "Dt of Admission",
            },
        ),
        Layout(
            "story",
            font="georgia",
            story=True,
            money="Rs. {}/-",
            total="Total Amount",
            after_total=("Rupees Fifty Thousand Only|",),
            date="%d %B %Y",
            title_name="Mr. ",
        ),
        Layout(
            "dash",
            font="verdana",
            size=22,
            pairs="dash",
            date="%d/%m/%y",
            columns=("no", "code", "item", "amount"),
            bill_title="HOSPITAL BILL CUM RECEIPT",
            summary_title="DISCHARGE CARD",
            total="Net Payable",
            before_total=("Total Discount|0.00",),
            room="fields",
            labels={"room": "Ward/Bed Category", "diagnosis": "Final Diagnosis", "name": "Name"},
        ),
        Layout(
            "timed",
            pairs="column",
            date="%d/%m/%Y 10:35 AM",
            labels={
                "admitted": "Admission Date & Time",
                "discharged": "Discharge Date & Time",
                "diagnosis": "Diagnosis at Discharge",
                "bill_no": "Invoice No.",
                "policy": "Insurance Policy Number",
            },
            total="TOTAL",
            room="at",
        ),
    ),
    "B": (
        Layout(
            "corporate",
            font="calibri",
            size=28,
            pairs="column",
            bill_title="TAX INVOICE / BILL OF SUPPLY",
            columns=("no", "item", "code", "qty", "rate", "amount"),
            heads={"no": "#", "item": "Service Name", "code": "SAC", "amount": "Total"},
            labels={
                "name": "Name of the Patient",
                "admitted": "Admitted Date",
                "discharged": "Discharged Date",
                "age": "Age / Gender",
                "diagnosis": "Primary Diagnosis",
            },
            room="table",
            total="Net Bill Amount",
            before_total=("Gross Amount|{}", "Less: Discount|0.00"),
            date="%d-%m-%Y",
            title_name="Mr ",
        ),
        Layout(
            "typed",
            font="cour",
            size=24,
            pairs="column",
            across=1,
            caps=True,
            columns=("item", "amount"),
            heads={"item": "DETAILS", "amount": "RS."},
            total="TOTAL RS.",
            room="at",
            date="%d-%b-%y",
        ),
        Layout(
            "boxes",
            font="tahoma",
            pairs="above",
            across=2,
            grid=True,
            heads={"item": "Charge Head", "amount": "Amount (INR)"},
            labels={
                "name": "Patient's Name",
                "admitted": "Date & Time of Admission",
                "discharged": "Date & Time of Discharge",
                "room": "Room Category",
                "room_rate": "Tariff per day",
                "room_days": "Days Stayed",
            },
            room="fields",
            total="Total Payable",
            date="%d/%m/%Y 18:05",
        ),
        Layout(
            "receipt",
            font="trebuc",
            pairs="dash",
            across=1,
            money="{}",
            bill_title="IP BILL",
            summary_title="DISCHARGE REPORT",
            labels={"admitted": "Adm. Date", "discharged": "Dis. Date", "diagnosis": "Dx"},
            columns=("item", "qty", "rate", "amount"),
            heads={"item": "Particular", "amount": "Amt"},
            room="table",
            total="Bill Total",
            after_total=("Received by Card|{}", "Balance|0"),
        ),
        Layout(
            "letter",
            font="times",
            size=28,
            story=True,
            columns=("no", "item", "amount"),
            total="Total Hospital Charges",
            before_total=("Subtotal|{}",),
            labels={"room": "Accommodation"},
            room="fields",
            date="%B %d, %Y",
            title_name="Smt. ",
        ),
        Layout(
            "bare columns",
            font="segoeui",
            size=24,
            pairs="bare",
            across=2,
            columns=("date", "item", "amount"),
            labels={
                "name": "Patient Name",
                "discharged": "Discharge Date",
                "admitted": "Admission Date",
            },
            heads={"item": "Item Description", "amount": "Value"},
            total="Final Amount",
            money="INR {}",
            date="%Y-%m-%d",
            room="at",
        ),
    ),
    "C": (
        Layout(
            "ward slip",
            font="calibri",
            size=28,
            pairs="column",
            date="%d-%b-%Y",
            bill_title="IPD FINAL BILL",
            summary_title="DISCHARGE SUMMARY / CARD",
            labels={
                "name": "Patient",
                "admitted": "Adm Dt",
                "discharged": "Disch Dt",
                "diagnosis": "Final Dx",
                "room": "Bed Class",
                "room_rate": "Bed Charge / Day",
                "room_days": "LOS (days)",
            },
            room="fields",
            columns=("no", "date", "item", "amount"),
            heads={"no": "Sr", "item": "Head", "amount": "Net (Rs)"},
            total="Nett Amount",
            before_total=("Gross|{}", "Concession|0.00"),
        ),
        Layout(
            "trust hospital",
            font="georgia",
            size=25,
            story=True,
            bill_title="STATEMENT OF ACCOUNT",
            summary_title="CLINICAL SUMMARY AT DISCHARGE",
            labels={"name": "Name of Inpatient", "admitted": "From", "discharged": "To"},
            columns=("item", "qty", "rate", "amount"),
            heads={"item": "Nature of Charge", "qty": "Units", "amount": "Sum"},
            room="table",
            total="Total Due",
            after_total=("Paid by Patient|0.00",),
            money="{}/-",
            date="%d %B %Y",
            title_name="Shri ",
        ),
        Layout(
            "software",
            font="tahoma",
            size=22,
            pairs="above",
            across=4,
            bill_title="INPATIENT BILL SUMMARY",
            labels={
                "name": "Guest Name",
                "admitted": "Check-in",
                "discharged": "Check-out",
                "bill_no": "Document No",
                "bill_date": "Document Date",
                "policy": "Payer Ref / Policy",
                "diagnosis": "Principal Diagnosis",
            },
            columns=("code", "item", "qty", "rate", "amount"),
            heads={"item": "Service Description", "rate": "Unit Price", "amount": "Line Total"},
            total="Invoice Total",
            before_total=("CGST 0%|0.00", "SGST 0%|0.00"),
            room="table",
            date="%d/%m/%Y 09:15",
        ),
        Layout(
            "old printer",
            font="cour",
            size=22,
            pairs="bare",
            across=1,
            caps=True,
            bill_title="CASH/CREDIT BILL",
            labels={
                "name": "Name",
                "admitted": "Admn. Date",
                "discharged": "Disc. Date",
                "diagnosis": "Diag.",
            },
            columns=("no", "item", "amount"),
            heads={"no": "SL", "item": "DESCRIPTION", "amount": "RS. PS."},
            total="TOT. AMT.",
            after_total=("ADVANCE|10,000.00", "BAL. AMT.|{less}"),
            date="%d/%m/%y",
        ),
        Layout(
            "clinic form",
            font="verdana",
            size=21,
            pairs="dash",
            grid=True,
            bill_title="NURSING HOME BILL",
            summary_title="DISCHARGE NOTE",
            labels={
                "admitted": "Date of Adm.",
                "discharged": "Date of Dis.",
                "diagnosis": "Diagnosed As",
                "room": "Accommodation Type",
                "room_rate": "Rent per Day",
                "room_days": "Total Days",
            },
            room="fields",
            heads={"item": "Charges For", "amount": "Rupees"},
            total="Grand Total (INR)",
            money="Rs {}",
            date="%d.%m.%y",
            title_name="Ms. ",
        ),
    ),
}

_KNOWN = {layout.name: layout for layouts in SETS.values() for layout in layouts}
SETS["D"] = (
    replace(_KNOWN["plain"], name="care title", summary_title="DAY CARE SUMMARY", care="title"),
    replace(_KNOWN["boxes"], name="care field", care="Type of Admission|Day Care"),
    replace(_KNOWN["letter"], name="care story", care="It was done as a day-care procedure."),
    replace(_KNOWN["typed"], name="care capitals", care="Admitted to the day care unit."),
    replace(_KNOWN["dash"], name="care dates", care=""),
)
SETS["E"] = (
    Layout(
        "district",
        font="times",
        size=27,
        pairs="column",
        date="%d/%m/%Y",
        hospital="Kaveri District Hospital",
        address="Station Road, Erode 638001   Tel 0424 555 0188",
        bill_title="INPATIENT BILL",
        summary_title="DISCHARGE SUMMARY SHEET",
        labels={
            "name": "Patient's Full Name",
            "admitted": "Admitted on",
            "discharged": "Discharged on",
            "diagnosis": "Diagnosis (Final)",
            "room": "Ward Type",
            "room_rate": "Ward Charge per Day",
            "room_days": "Days in Ward",
        },
        room="fields",
        columns=("no", "item", "qty", "rate", "amount"),
        heads={"no": "Sl", "item": "Service", "amount": "Amount"},
        total="Total Amount Payable",
        before_total=("Sub-total|{}",),
    ),
    Layout(
        "city chain",
        font="segoeui",
        size=23,
        pairs="above",
        across=3,
        grid=True,
        date="%d %b %Y",
        hospital="Meridian Hospitals Pvt Ltd",
        address="Plot 7, Ring Road, Surat 395002   www.meridian.example",
        bill_title="FINAL TAX INVOICE",
        summary_title="DISCHARGE SUMMARY",
        labels={
            "name": "Patient",
            "bill_no": "Invoice Number",
            "bill_date": "Invoice Date",
            "policy": "Policy Number",
            "admitted": "Admission",
            "discharged": "Discharge",
        },
        columns=("code", "item", "qty", "rate", "amount"),
        heads={"code": "SAC", "item": "Description", "rate": "Unit Rate", "amount": "Amount (₹)"},
        room="table",
        money="₹ {}.00",
        total="Total Invoice Value",
        after_total=("Amount in words: as above|",),
        items={
            "Room rent": "Room charges",
            "Pharmacy": "Medicines",
            "Diagnostics": "Investigations",
            "OT charges": "Operation theatre charges",
        },
    ),
    Layout(
        "nursing home",
        font="trebuc",
        size=25,
        pairs="inline",
        across=1,
        date="%d-%m-%y",
        hospital="Dr. Pawar Nursing Home",
        address="Near Bus Stand, Satara 415001",
        bill_title="BILL",
        summary_title="DISCHARGE CARD",
        labels={
            "name": "Pt Name",
            "admitted": "D.O.A.",
            "discharged": "D.O.D.",
            "diagnosis": "Provisional / Final Diagnosis",
        },
        columns=("item", "amount"),
        heads={"item": "Particulars", "amount": "Rs."},
        total="Total Rs.",
        money="{}/-",
        title_name="Mr. ",
        items={"Room rent": "Bed charges", "Doctor visit charges": "Consultant visit charges"},
    ),
    Layout(
        "trust letter",
        font="georgia",
        size=26,
        story=True,
        pairs="bare",
        date="%d %B, %Y",
        hospital="Shanti Seva Charitable Trust Hospital",
        address="Civil Lines, Ajmer 305001   Phone 0145 555 0119",
        bill_title="PATIENT ACCOUNT STATEMENT",
        summary_title="SUMMARY OF DISCHARGE",
        labels={"name": "Name of Patient", "bill_no": "Statement No"},
        columns=("no", "item", "amount"),
        heads={"item": "Charges", "amount": "Amount in Rs"},
        total="Net Amount Payable",
        before_total=("Total Charges|{}", "Trust Concession|0.00"),
        title_name="Smt ",
        room="at",
    ),
    Layout(
        "own words",
        font="calibri",
        size=28,
        pairs="dash",
        date="%d/%b/%Y",
        hospital="Lakeview Multicare",
        address="MG Road, Kochi 682016",
        bill_title="CONSOLIDATED FINAL BILL",
        summary_title="DISCHARGE SUMMARY",
        labels={"admitted": "Date Admitted", "discharged": "Date Discharged"},
        columns=("no", "date", "item", "amount"),
        heads={"item": "Item", "amount": "Charge"},
        total="Final Bill Amount",
        room="fields",
        items={
            "Nursing charges": "Nursing care",
            "Pharmacy": "Drugs and medicines",
            "Diagnostics": "Lab and imaging",
            "Consumables": "Ward supplies",
        },
    ),
    Layout(
        "dot matrix",
        font="cour",
        size=21,
        caps=True,
        pairs="column",
        across=2,
        date="%d-%m-%Y %H:%M",
        hospital="Govind Memorial Hospital",
        address="Mall Road, Kanpur 208001",
        bill_title="IPD BILL CUM RECEIPT",
        summary_title="DISCHARGE SUMMARY",
        labels={
            "name": "Patient Name",
            "admitted": "DOA",
            "discharged": "DOD",
            "bill_no": "Receipt No",
        },
        columns=("no", "item", "qty", "rate", "amount"),
        heads={"no": "NO", "item": "PARTICULARS", "amount": "TOTAL"},
        room="table",
        total="NET TOTAL",
        after_total=("PAID|0.00", "DUE|{}"),
    ),
)
SETS["F"] = (
    Layout(
        "civil hospital",
        font="times",
        size=26,
        pairs="inline",
        date="%d.%m.%Y",
        hospital="Civil Hospital and Research Institute",
        address="Collectorate Road, Latur 413512",
        bill_title="INDOOR PATIENT BILL",
        summary_title="DISCHARGE CARD",
        labels={
            "name": "Name",
            "admitted": "Dt. of Admission",
            "discharged": "Dt. of Discharge",
            "bill_no": "Hospital Bill No",
            "bill_date": "Dated",
            "diagnosis": "Disease / Diagnosis",
        },
        heads={"no": "Sr. No.", "item": "Details of Charges", "amount": "Amount Rs."},
        total="Total Hospital Bill",
    ),
    Layout(
        "smart hospital",
        font="segoeui",
        size=24,
        pairs="column",
        date="%d-%b-%Y %I:%M %p",
        hospital="Nova Care Super Speciality Hospital",
        address="Sector 21, Gurugram 122016   care@nova.example",
        bill_title="INTERIM / FINAL BILL OF PATIENT",
        summary_title="IN-PATIENT DISCHARGE SUMMARY",
        labels={
            "admitted": "Admission Date/Time",
            "discharged": "Discharge Date/Time",
            "bill_no": "Bill Number",
            "diagnosis": "Diagnosis on Discharge",
            "room": "Bed Category",
        },
        columns=("no", "code", "item", "qty", "rate", "amount"),
        heads={"code": "Item Code", "item": "Item Name", "amount": "Net Amount"},
        room="table",
        total="Net Payable Amount",
        before_total=("Gross Bill|{}", "Hospital Discount|0.00"),
        items={
            "Surgeon fees": "Surgeon professional charges",
            "Diagnostics": "Laboratory investigations",
            "Pharmacy": "Medicines and drugs",
        },
    ),
    Layout(
        "register",
        font="verdana",
        size=21,
        pairs="above",
        across=4,
        date="%d/%m/%Y",
        hospital="Ashirwad Maternity and General Hospital",
        address="Temple Street, Mysuru 570001",
        bill_title="BILL CUM RECEIPT",
        summary_title="DISCHARGE SLIP",
        labels={
            "name": "Patient Details",
            "admitted": "In Date",
            "discharged": "Out Date",
            "bill_no": "Receipt Number",
            "bill_date": "Receipt Date",
        },
        columns=("date", "item", "qty", "amount"),
        heads={"date": "Dt.", "item": "Charges Description", "amount": "Rs."},
        total="Total Charges Incurred",
        after_total=("Amount Received|{}",),
        money="{}",
        grid=True,
    ),
    Layout(
        "doctor letter",
        font="georgia",
        size=27,
        story=True,
        pairs="inline",
        date="%d %b %Y",
        hospital="St. Joseph Mission Hospital",
        address="Church Road, Kottayam 686001",
        bill_title="ACCOUNT OF HOSPITAL CHARGES",
        summary_title="DISCHARGE LETTER",
        labels={"name": "Patient", "room": "Stay", "bill_no": "Account No"},
        columns=("item", "amount"),
        heads={"item": "Charges towards", "amount": "Amount"},
        total="Sum Total",
        money="Rs. {}",
        title_name="Mrs ",
    ),
    Layout(
        "mixed names",
        font="calibri",
        size=27,
        pairs="column",
        across=1,
        date="%b %d, %Y",
        hospital="Greenfield Health City",
        address="IT Park Road, Coimbatore 641014",
        bill_title="IP FINAL BILL SUMMARY",
        labels={
            "name": "Name of the Insured Patient",
            "admitted": "Date of Hospitalisation",
            "discharged": "Date of Discharge",
            "diagnosis": "Final Diagnosis",
        },
        room="fields",
        heads={"item": "Billing Head", "amount": "Billed Amount"},
        total="Total Billed Amount",
        items={
            "Room rent": "Room rent and boarding",
            "Nursing charges": "Nursing and RMO charges",
            "Anaesthetist fees": "Anaesthesia professional fee",
            "Diagnostics": "Pathology and radiology",
            "Consumables": "Surgical disposables",
        },
    ),
    Layout(
        "thermal",
        font="cour",
        size=22,
        caps=True,
        pairs="inline",
        across=1,
        date="%d/%m/%y %H:%M",
        hospital="Balaji Accident Hospital",
        address="Bypass Road, Nellore 524001",
        bill_title="FINAL BILL",
        summary_title="DISCHARGE SUMMARY",
        labels={
            "name": "Pt. Name",
            "admitted": "D.O.Adm",
            "discharged": "D.O.Dis",
            "bill_no": "Bill #",
            "diagnosis": "Diagnosis",
        },
        columns=("item", "amount"),
        heads={"item": "Item", "amount": "Amt"},
        total="Grand Tot.",
        after_total=("Thank you|",),
        money="{}.00",
    ),
)
SETS["G"] = (
    Layout(
        "railway hospital",
        font="arial",
        size=25,
        pairs="column",
        across=2,
        date="%d/%m/%Y",
        hospital="Divisional Railway Hospital",
        address="Station Road, Hubballi 580020",
        bill_title="INPATIENT CHARGES BILL",
        summary_title="CASE SUMMARY AND DISCHARGE RECORD",
        labels={
            "name": "Patient's Name",
            "admitted": "Admitted On",
            "discharged": "Discharged On",
            "bill_no": "Bill Ref. No",
            "diagnosis": "Clinical Diagnosis",
            "policy": "Insurance Policy No",
        },
        columns=("no", "item", "rate", "qty", "amount"),
        heads={"no": "#", "item": "Head of Account", "amount": "Total (Rs)"},
        total="Aggregate Amount",
        items={"OT charges": "Operation theatre rent", "Doctor visit charges": "Physician visits"},
    ),
    Layout(
        "corporate",
        font="tahoma",
        size=23,
        pairs="above",
        across=3,
        date="%d %b %Y, %H:%M",
        hospital="Meridian Institute of Medical Sciences",
        address="Ring Road, Indore 452010   GSTIN 23AAAAA0000A1Z5",
        bill_title="PATIENT INVOICE",
        summary_title="DISCHARGE SUMMARY REPORT",
        labels={
            "name": "Patient",
            "admitted": "Admission",
            "discharged": "Discharge",
            "bill_no": "Invoice Number",
            "bill_date": "Invoice Date",
            "diagnosis": "Primary Diagnosis",
            "room": "Ward / Bed",
        },
        columns=("item", "qty", "rate", "amount"),
        heads={"item": "Service", "qty": "Units", "rate": "Price", "amount": "Net Value"},
        before_total=("Taxable Value|{}", "GST (exempt)|0.00"),
        total="Invoice Total",
        after_total=("Patient Payable|0.00",),
        items={"Consumables": "Medical consumables", "Nursing charges": "Nursing services"},
        grid=True,
    ),
    Layout(
        "nursing home",
        font="cambria",
        size=28,
        story=True,
        pairs="dash",
        date="%d-%m-%Y",
        hospital="Dr. Pathak Nursing Home",
        address="Civil Lines, Jabalpur 482001",
        bill_title="FINAL BILL",
        summary_title="DISCHARGE CERTIFICATE",
        labels={"name": "Name of Patient", "bill_no": "Sr. No", "bill_date": "Date"},
        columns=("no", "item", "amount"),
        heads={"no": "No", "item": "Description of Charges", "amount": "Rupees"},
        total="Total Rs.",
        after_total=("Received with thanks|{}",),
        money="{}/-",
        title_name="Smt. ",
        items={"Pharmacy": "Medicine charges", "Diagnostics": "X-ray and lab tests"},
    ),
    Layout(
        "chain hospital",
        font="trebuc",
        size=24,
        pairs="column",
        date="%B %d, %Y",
        hospital="Unity Hospitals Private Limited",
        address="OMR, Chennai 600119   www.unity.example",
        bill_title="IP CREDIT BILL",
        summary_title="DISCHARGE NOTE",
        labels={
            "name": "Name of the Patient",
            "age": "Age / Gender",
            "admitted": "Date & Time of Admission",
            "discharged": "Date & Time of Discharge",
            "bill_no": "Credit Bill No",
            "diagnosis": "Diagnosis at Discharge",
        },
        columns=("date", "code", "item", "amount"),
        heads={"date": "Service Date", "code": "SAC", "item": "Service Name", "amount": "Value"},
        room="fields",
        total="Total Bill Value",
        before_total=("Total Before Discount|{}", "Less Discount|0.00"),
        items={"Surgeon fees": "Surgeon charges", "Room rent": "Bed charges"},
    ),
    Layout(
        "typewriter",
        font="consola",
        size=23,
        caps=True,
        pairs="inline",
        date="%d %b %y",
        hospital="Shanti Sadan Hospital",
        address="Fort Area, Vellore 632004",
        bill_title="HOSPITAL BILL",
        summary_title="PATIENT DISCHARGE REPORT",
        labels={
            "name": "Name",
            "admitted": "Admitted",
            "discharged": "Discharged",
            "bill_no": "Bill No",
            "diagnosis": "Diagnosed With",
        },
        columns=("no", "item", "qty", "amount"),
        heads={"no": "SL", "item": "Particulars of Service", "amount": "Rs. P."},
        total="Total Amount Due",
        after_total=("Less TPA Approved|0.00",),
    ),
    Layout(
        "own headings",
        font="verdana",
        size=22,
        pairs="column",
        across=1,
        date="%d-%b-%y",
        hospital="Sanjeevani Eye and General Hospital",
        address="Station Chowk, Nagpur 440001",
        bill_title="BILL OF SUPPLY",
        summary_title="DISCHARGE SUMMARY",
        labels={
            "name": "Beneficiary Name",
            "admitted": "Stay From",
            "discharged": "Stay Upto",
            "bill_no": "Document No",
            "bill_date": "Document Date",
            "diagnosis": "Nature of Illness",
        },
        room="table",
        heads={"item": "Expense Head", "amount": "Claimed (Rs)"},
        total="Overall Total",
    ),
)
for _set in ("E", "F", "G"):
    SETS[_set] = tuple(replace(layout, every_fraud=True) for layout in SETS[_set])

FIRST = "Aarti Bhavesh Chitra Dinesh Esha Farhan Gauri Harish Indira Jatin Kiran Lakshmi".split()
LAST = (
    "Chawla Deshpande Fernandes Ghosh Iyer Jadhav Khanna Mukherjee Nambiar Qureshi Shetty".split()
)
SURGICAL = {"Cataract", "Kidney stones", "Inguinal hernia", "Acute appendicitis"}
DAY_CARE = (
    "Cataract", "Kidney stones", "Chemotherapy", "Dialysis", "Tonsillectomy", "Upper GI endoscopy"
)  # fmt: skip
MEDICAL = {"Dengue fever", "Pneumonia", "Typhoid fever"}
PLANS = {"Starr Smart Health", "Starr Senior Care", "Starr Family Floater"}


def make_day_care(number: int, layout: Layout) -> dict[str, Any]:
    """One of each treatment. If the summary says day care, every second stay lasts a night."""
    rng = random.Random(f"{layout.name} {number}")  # noqa: S311
    rate = rng.choice([2500, 7000, 12000])
    amounts = [
        ("Room rent", rate),
        ("Nursing charges", rng.randrange(500, 3000, 50)),
        ("Surgeon fees", rng.randrange(8000, 40000, 500)),
        ("OT charges", rng.randrange(4000, 20000, 500)),
        ("Pharmacy", rng.randrange(400, 9000, 10)),
        ("Consumables", rng.randrange(400, 5000, 10)),
        *([("Gloves", rng.randrange(100, 900, 10))] if number % 3 == 0 else []),
    ]
    admitted = date(2027, 1, 1) + timedelta(days=rng.randrange(200))
    age = rng.randint(24, 78)
    return {
        "layout": layout.name,
        "altered": "",
        "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
        "age": age,
        "dob": f"{2027 - age}-01-01",
        "policy_number": f"STH2{rng.randrange(10**6):06}",
        "plan": rng.choice(sorted(PLANS)),
        "sum_insured": rng.choice([300000, 500000, 1000000]),
        "admitted": admitted.isoformat(),
        "discharged": (admitted + timedelta(days=number % 2 if layout.care else 0)).isoformat(),
        "diagnosis": DAY_CARE[number],
        "icu": False,
        "rate": rate,
        "days": 1,
        "bill_no": f"DC{number}/{rng.randrange(10**5):05}",
        "lines": amounts,
        "printed_total": sum(amount for _, amount in amounts),
    }


def make_claim(number: int, layout: Layout) -> dict[str, Any]:
    """Every third claim is altered: the total, then the discharge date."""
    if layout.care is not None:
        return make_day_care(number, layout)
    if layout.every_fraud and number == 6:
        return make_claim(0, layout) | {"altered": "duplicate"}
    rng = random.Random(f"{layout.name} {number}")  # noqa: S311
    diagnosis = rng.choice(sorted(SURGICAL | MEDICAL))
    days = rng.randint(1, 8)
    icu = rng.random() < 0.25
    rate = rng.choice([9000, 14000]) if icu else rng.choice([3500, 4800, 5000, 6500, 12000])
    rows = [("Room rent", rate * days), ("Nursing charges", rng.randrange(1500, 9000, 50))]
    if diagnosis in SURGICAL:
        rows += [
            ("Surgeon fees", rng.randrange(15000, 60000, 500)),
            ("Anaesthetist fees", rng.randrange(5000, 15000, 500)),
            ("OT charges", rng.randrange(8000, 25000, 500)),
        ]
    else:
        rows.append(("Doctor visit charges", rng.randrange(2000, 12000, 100)))
    rows += [(i, rng.randrange(400, 14000, 10)) for i in ("Pharmacy", "Diagnostics", "Consumables")]
    extra = ("Gloves", "Admission kit", "Telephone charges", "Toiletries", "Attendant charges")
    rows += [(i, rng.randrange(100, 900, 10)) for i in rng.sample(extra, rng.randint(0, 3))]
    admitted = date(2026, 1, 5) + timedelta(days=rng.randrange(330))
    kind = {2: "total", 5: "dates"}.get(number, "")
    billed = sum(amount for _, amount in rows)
    age = rng.randint(24, 78)
    claim = {
        "layout": layout.name,
        "altered": kind,
        "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
        "age": age,
        "dob": f"{2026 - age}-01-02",
        "policy_number": f"STH2{rng.randrange(10**6):06}",
        "plan": rng.choice(sorted(PLANS)),
        "sum_insured": rng.choice([300000, 500000, 1000000]),
        "admitted": admitted.isoformat(),
        "discharged": (admitted + timedelta(days=-2 if kind == "dates" else days)).isoformat(),
        "diagnosis": diagnosis,
        "icu": icu,
        "rate": rate,
        "days": days,
        "bill_no": f"{layout.name[:3].upper()}/{rng.randrange(10**5):05}",
        "lines": rows,
        "printed_total": billed + (rng.choice([10000, 20000]) if kind == "total" else 0),
    }
    if layout.every_fraud:
        claim["usual_names"] = [item for item, _ in rows]
        claim["lines"] = [(layout.items.get(item, item), amount) for item, amount in rows]
        if number == 3:
            first, last = str(claim["name"]).split()
            other = rng.choice([name for name in LAST if name != last])
            someone = {"summary_name": f"{first} {other}", "summary_age": age - 14}
            claim |= {"altered": "name"} | someone
    return claim


class Canvas:
    def __init__(self, layout: Layout, fonts: Path) -> None:
        self.layout, self.fonts = layout, fonts
        self.image = Image.new("RGB", (WIDTH, HEIGHT), "white")
        self.draw = ImageDraw.Draw(self.image)
        self.y = 110

    def font(self, scale: float = 1, bold: bool = False) -> ImageFont.FreeTypeFont:
        bolder = {"segoeui": "segoeuib", "trebuc": "trebucbd"}
        name = bolder.get(self.layout.font, self.layout.font + "bd") if bold else self.layout.font
        path = self.fonts / f"{name}.ttf"
        if not path.exists():
            path = self.fonts / f"{self.layout.font}b.ttf"
        return ImageFont.truetype(str(path), round(self.layout.size * scale))

    def text(
        self, x: float, text: str, scale: float = 1, bold: bool = False, end: bool = False
    ) -> None:
        text = text.upper() if self.layout.caps else text
        font = self.font(scale, bold)
        x -= self.draw.textlength(text, font) if end else 0
        self.draw.text((x, self.y), text, (25, 25, 35), font)

    def down(self, lines: float = 1) -> None:
        self.y += round(self.layout.size * 1.75 * lines)

    def heading(self, title: str) -> None:
        self.text(110, self.layout.hospital, 1.5, bold=True)
        self.down(1.4)
        self.text(110, self.layout.address, 0.8)
        self.down(1.2)
        self.text(560, title, 1.25, bold=True)
        self.down(1.8)

    def pairs(self, items: Pairs) -> None:
        layout = self.layout
        width = (WIDTH - 220) // layout.across
        for start in range(0, len(items), layout.across):
            for column, (label, value) in enumerate(items[start : start + layout.across]):
                x = 110 + column * width
                if layout.pairs == "above":
                    self.text(x, label, 0.75)
                    self.y += layout.size
                    self.text(x, value, bold=True)
                    self.y -= layout.size
                elif layout.pairs in ("inline", "dash"):
                    self.text(x, label + (": " if layout.pairs == "inline" else " - ") + value)
                else:
                    self.text(x, label)
                    colon = ": " if layout.pairs == "column" else ""
                    self.text(x + width * (0.45 if layout.across > 1 else 0.3), colon + value)
                if layout.grid:
                    tall = layout.size * (2.5 if layout.pairs == "above" else 1.75)
                    box = (x - 12, self.y - 8, x + width - 12, self.y - 8 + tall)
                    self.draw.rectangle(box, outline=(120, 120, 120))
            self.down(1.45 if layout.pairs == "above" else 1)
        self.down(0.6)

    def table(self, claim: dict[str, Any]) -> None:
        layout = self.layout
        heads = HEADS | layout.heads
        widths = {"no": 90, "date": 210, "code": 150, "qty": 110, "rate": 210, "amount": 270}
        rest = WIDTH - 220 - sum(widths[c] for c in layout.columns if c != "item")
        widths["item"] = rest

        def row(cells: dict[str, str], bold: bool = False) -> None:
            x = 110
            for column in layout.columns:
                right = column in ("qty", "rate", "amount")
                self.text(
                    x + (widths[column] - 14 if right else 0), cells.get(column, ""), 1, bold, right
                )
                if layout.grid:
                    box = (
                        x - 10,
                        self.y - 8,
                        x + widths[column] - 10,
                        self.y - 8 + layout.size * 1.75,
                    )
                    self.draw.rectangle(box, outline=(120, 120, 120))
                x += widths[column]
            self.down()

        row(heads, bold=True)
        for number, (item, amount) in enumerate(claim["lines"], 1):
            qty = claim["days"] if number == 1 else 1
            row(
                {
                    "no": str(number),
                    "date": show(claim["admitted"], layout).split(" 1")[0],
                    "code": f"99{number + 30}",
                    "item": item,
                    "qty": str(qty),
                    "rate": rupees(amount // qty, layout),
                    "amount": rupees(amount, layout),
                }
            )
        self.down(0.4)
        total = claim["printed_total"]
        ends = [*layout.before_total, f"{layout.total}|{{}}", *layout.after_total]
        for entry in ends:
            label, value = entry.split("|")
            value = value.format(rupees(total, layout), less=rupees(total - 10000, layout))
            self.text(WIDTH - 720 if value else 110, label, 1, bold=label == layout.total)
            self.text(WIDTH - 124, value, 1, label == layout.total, end=True)
            self.down()

    def paragraph(self, text: str) -> None:
        line = ""
        for word in text.split():
            if self.draw.textlength(f"{line} {word}", self.font()) > WIDTH - 220:
                self.text(110, line)
                self.down(0.85)
                line = ""
            line = f"{line} {word}".strip()
        self.text(110, line)
        self.down(1.4)


def show(day: str, layout: Layout) -> str:
    return date.fromisoformat(day).strftime(layout.date)


def rupees(amount: int, layout: Layout) -> str:
    """Indian grouping: 1,00,000."""
    head, tail = divmod(amount, 1000)
    text = f"{tail:03}" if head else str(tail)
    while head:
        head, part = divmod(head, 100)
        text = (f"{part:02}" if head else str(part)) + "," + text
    return layout.money.format(text)


def draw(claim: dict[str, Any], layout: Layout, fonts: Path) -> dict[str, Image.Image]:
    names = LABELS | layout.labels
    name = layout.title_name + claim["name"]
    age = f"{claim['age']} Y / F"
    admitted, discharged = show(claim["admitted"], layout), show(claim["discharged"], layout)
    kind = "ICU" if claim["icu"] else "Single room"
    stay: Pairs = [(names["admitted"], admitted), (names["discharged"], discharged)]
    room: Pairs = []
    if layout.room == "at":
        room = [(names["room"], f"{kind} @ Rs {claim['rate']:,}/day x {claim['days']}")]
    else:
        room = [(names["room"], "ICU" if claim["icu"] else "Single Private")]
    if layout.room == "fields":
        room += [
            (names["room_rate"], rupees(claim["rate"], layout)),
            (names["room_days"], str(claim["days"])),
        ]

    bill = Canvas(layout, fonts)
    bill.heading(layout.bill_title)
    bill.pairs(
        [
            (names["bill_no"], claim["bill_no"]),
            (names["bill_date"], discharged),
            (names["name"], name),
            (names["age"], age),
            (names["policy"], claim["policy_number"]),
            *stay,
            *room,
        ]
    )
    bill.table(claim)

    years = claim.get("summary_age", claim["age"])
    name = layout.title_name + claim.get("summary_name", claim["name"])
    age = f"{years} Y / F"
    summary = Canvas(layout, fonts)
    summary.heading(layout.summary_title)
    coded = f"{claim['diagnosis']} (K35.8)"
    if layout.story:
        summary.pairs([(names["name"], name), (names["age"], age)])
        summary.paragraph(
            f"{name}, {years} years, was admitted on {admitted} with a history of pain and "
            f"fever for three days. The final diagnosis was {coded}. The patient was treated, "
            f"recovered well and was discharged on {discharged} in stable condition."
        )
    else:
        summary.pairs(
            [
                (names["name"], name),
                (names["age"], age),
                *stay,
                (names["doctor"], "Dr. S. Kulkarni"),
                (names["diagnosis"], coded),
            ]
        )
        summary.paragraph("Course in hospital: the patient was treated and recovered well.")
        summary.paragraph("Review after one week. Take medicines as advised.")

    if layout.care and layout.care != "title":
        if "|" in layout.care:
            label, value = layout.care.split("|")
            summary.pairs([(label, value)])
        else:
            summary.paragraph(layout.care)

    card = Canvas(layout, fonts)
    card.heading(layout.card_title)
    card.pairs(
        [
            (names["member"], claim["name"]),
            (names["policy"], claim["policy_number"]),
            (names["dob"], show(claim["dob"], layout)),
            (names["plan"], claim["plan"]),
            (names["si"], rupees(claim["sum_insured"], layout)),
        ]
    )
    card.image = card.image.crop((0, 0, WIDTH, 1100))
    return {"bill": bill.image, "discharge": summary.image, "id": card.image}


def scan(image: Image.Image, rng: random.Random) -> bytes:
    """A little tilt, blur and dirt, like a phone or office scanner."""
    image = image.rotate(rng.uniform(-3, 3), Image.Resampling.BICUBIC, expand=True)
    image = image.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.9)))
    pixels = np.asarray(image, dtype=np.int16)
    noise = np.random.default_rng(rng.randrange(10**6)).normal(0, 7, pixels.shape)
    out = io.BytesIO()
    noisy = Image.fromarray(np.clip(pixels + noise, 0, 255).astype(np.uint8))
    noisy.save(out, "JPEG", quality=75)
    return out.getvalue()


def make(job: tuple[Layout, int, Path, Path | None]) -> tuple[str, dict[str, Any]]:
    from app.extraction import ocr
    from app.extraction.files import render

    layout, number, fonts, images = job
    claim = make_claim(number, layout)
    rng = random.Random(f"scan {layout.name} {number}")  # noqa: S311
    pages = {}
    for kind, image in draw(claim, layout, fonts).items():
        data = scan(image, rng)
        if images:
            (images / f"{layout.name.replace(' ', '_')}_{number}_{kind}.jpg").write_bytes(data)
        (page,) = render(data)
        words = asdict(ocr.read(page.image))
        words["words"] = [[w["text"], w["box"], w["confidence"], w["line"]] for w in words["words"]]
        pages[kind] = words
    return f"{layout.name} {number}", {"truth": claim, "pages": pages}


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("set", choices=SETS)
    parser.add_argument("--fonts", type=Path, required=True)
    parser.add_argument("--images", type=Path)
    given = parser.parse_args(arguments)
    jobs = [
        (layout, n, given.fonts, given.images)
        for layout in SETS[given.set]
        for n in range(CLAIMS_PER_LAYOUT + 2 * layout.every_fraud)
    ]
    with ProcessPoolExecutor(5) as pool:
        saved = dict(pool.map(make, jobs))
    text = json.dumps(saved, ensure_ascii=False, separators=(",", ":"))
    path = REPO / "fixtures" / f"new_layouts_{given.set}.json.gz"
    path.write_bytes(gzip.compress(text.encode(), mtime=0))


if __name__ == "__main__":
    main()
