import pytest

from app.db.models import DocType
from app.extraction.classify import classify


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("City Hospital FINAL BILL / INVOICE Bill No: 1 Particulars Amount TOTAL", DocType.BILL),
        ("In-patient Bill\nBill Number 77\nRoom rent 5,000\nGrand Total 9,000", DocType.BILL),
        ("DISCHARGE SUMMARY Name Date of admission Diagnosis: Cataract", DocType.DISCHARGE),
        ("STARR HEALTH INSURANCE Member Policy No Plan DOB Sum insured", DocType.ID),
        ("Dr. P. Sinha MBBS, MS Clinic Rx Tab Ibuprofen 400", DocType.PRESCRIPTION),
        ("Precision Diagnostics Lab Collected Haemoglobin 14.0 g/dL", DocType.LAB),
        ("LABORATORY REPORT Hemoglobin", DocType.LAB),
        ("Trust Hospital SUMMARY OF DISCHARGE Name of Patient", DocType.DISCHARGE),
        ("Discharge Certificate Name Age", DocType.DISCHARGE),
        ("Asha Rao was admitted on 1 May with fever and discharged on 3 May", DocType.DISCHARGE),
        ("STATEMENT OF ACCOUNT Room rent 5,000 Total 9,000", DocType.BILL),
        ("PATIENT ACCOUNT STATEMENT Room rent 5,000 Total 9,000", DocType.BILL),
    ],
)
def test_known_pages(text: str, expected: DocType) -> None:
    assert classify(text) is expected


@pytest.mark.parametrize(
    "text", ["", "Summary", "Consent form for surgery", "Total", "Invoice", "Diagnosis: fever"]
)
def test_unclear_pages_are_left_open(text: str) -> None:
    assert classify(text) is None


def test_a_mixed_page_is_left_open() -> None:
    assert classify("Lab report Haemoglobin / Prescription MBBS") is None


def test_a_bill_that_mentions_a_diagnosis_and_lab_charges_is_a_bill() -> None:
    text = "FINAL BILL Bill No 5 Diagnosis Fever Diagnostics lab 2,800 Particulars Amount Total"
    assert classify(text) is DocType.BILL
