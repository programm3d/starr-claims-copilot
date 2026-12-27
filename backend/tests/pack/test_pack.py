"""Every page of the claims pack against the checked transcription. Run with `pytest -m pack`."""

import json
import os
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import cache, partial
from multiprocessing import current_process, get_context
from pathlib import Path
from typing import Any, NamedTuple

import cv2
import numpy as np
import pytest

from app.extraction import ocr
from app.extraction.classify import classify
from app.extraction.extract import PageInput, extract
from app.extraction.files import render
from tools.save_ocr import load

REPO = Path(__file__).parents[3]
CLAIMS = REPO / "1797832538736-starr_claims_v1" / "claims"
FIXTURE = json.loads((REPO / "fixtures" / "transcribed_claims.json").read_text("utf-8"))
PAGES = [(claim, name) for claim, data in FIXTURE.items() for name in data["doc_types"]]
READERS = 4
"""Each needs over 1 GB."""
NAMES = {"rx": "prescription"}

pytestmark = [
    pytest.mark.pack,
    pytest.mark.skipif(not CLAIMS.exists(), reason="the claims pack is not here"),
]


class Result(NamedTuple):
    claim: str
    name: str
    kind: str | None
    text: str
    quarter_turns: int
    boxes_checked: int
    boxes_wrong: list[tuple[str, str]]


def take_own_cores() -> None:
    """Without this the readers fight over the cores and take several times longer."""
    cores = sorted(os.sched_getaffinity(0))
    share = cores[int(current_process().name.rsplit("-", 1)[1]) % READERS :: READERS]
    os.sched_setaffinity(0, share or cores)


def readers() -> ProcessPoolExecutor:
    return ProcessPoolExecutor(READERS, get_context("spawn"), initializer=take_own_cores)


def squash(text: str) -> str:
    return re.sub(r"\s", "", text)


@cache
def second_reader() -> Any:
    from rapidocr import RapidOCR

    return RapidOCR(
        params={"Global.log_level": "error", "EngineConfig.onnxruntime.intra_op_num_threads": 2}
    )


def read_one(page: tuple[str, str]) -> Result:
    claim, name = page
    (rendered,) = render((CLAIMS / claim / name).read_bytes())
    text = ocr.read(rendered.image)
    kind = classify(text.text)
    # Reading only the pixels inside a box on the original page must give the same word.
    checked, wrong = 0, []
    # Not on prescriptions: handwritten 1 and 7 look alike, so even a perfect box reads differently.
    printed = text.words if kind != "prescription" else ()
    for word in printed:
        if re.fullmatch(r"STH\d{7}|\d{4}-\d\d-\d\d|[\d,]{5,}\.00", word.text) and checked < 4:
            left, top, right, bottom = word.box
            crop = rendered.image[top:bottom, left:right]
            turn = cv2.getRotationMatrix2D((crop.shape[1] / 2, crop.shape[0] / 2), text.tilt, 1)
            level = cv2.warpAffine(
                crop, turn, (crop.shape[1], crop.shape[0]), borderMode=cv2.BORDER_REPLICATE
            )
            again = second_reader()(np.ascontiguousarray(level), use_det=False, use_cls=False)
            checked += 1
            if ocr.tidy(squash("".join(again.txts))) != word.text:
                wrong.append((word.text, "".join(again.txts)))
    return Result(claim, name, kind, squash(text.text), text.quarter_turns, checked, wrong)


@pytest.fixture(scope="module")
def results() -> list[Result]:
    with readers() as pool:
        return list(pool.map(read_one, PAGES, chunksize=4))


def test_every_page_is_sorted_correctly(results: list[Result]) -> None:
    wrong = []
    for r in results:
        expected = FIXTURE[r.claim]["doc_types"][r.name]
        if r.kind != NAMES.get(expected, expected):
            wrong.append((r.claim, r.name, expected, r.kind))
    assert len(results) == 286
    assert wrong == []
    assert [r for r in results if r.quarter_turns] == []


def turned_wrongly(numbered: tuple[int, tuple[str, str]]) -> tuple[str, str, int] | None:
    number, (claim, name) = numbered
    turns = number % 3 + 1
    (page,) = render((CLAIMS / claim / name).read_bytes())
    text = ocr.read(np.ascontiguousarray(np.rot90(page.image, turns)))
    expected = FIXTURE[claim]["doc_types"][name]
    right = text.quarter_turns == 4 - turns and classify(text.text) == NAMES.get(expected, expected)
    return None if right else (claim, name, turns)


def test_sideways_and_upside_down_pages() -> None:
    with readers() as pool:
        wrong = [w for w in pool.map(turned_wrongly, enumerate(PAGES[::7])) if w]
    assert wrong == []


def test_boxes_fit_the_original_image(results: list[Result]) -> None:
    checked = sum(r.boxes_checked for r in results)
    wrong = [(r.claim, r.name, w) for r in results for w in r.boxes_wrong]
    print(f"{checked} boxes, {len(wrong)} read differently: {wrong}")
    assert checked > 500
    assert wrong == []


def test_printed_values_are_read(results: list[Result]) -> None:
    amount = "{:,}.00".format
    found: Counter[str] = Counter()
    total: Counter[str] = Counter()
    missed = []

    def look(r: Result, kind: str, values: list[str]) -> None:
        text = r.text
        for value in map(squash, values):
            total[kind] += 1
            if value in text:
                found[kind] += 1
                text = text.replace(value, "\0", 1)
            else:
                missed.append((r.claim, r.name, kind, value))

    for r in results:
        claim, see = FIXTURE[r.claim], partial(look, r)
        bill, stay, card = claim["bill"], claim["discharge"], claim["id_card"]
        match r.kind:
            case "bill":
                see("key", [bill["bill_no"], claim["policy_number"], amount(bill["printed_total"])])
                see("key", [bill["bill_date"], bill["admitted"], bill["discharged"]])
                see("amount", [amount(line["amount"]) for line in bill["lines"]])
                see("item", [line["item"] for line in bill["lines"]])
            case "discharge":
                see("key", [stay["admitted"], stay["discharged"], stay["diagnosis"]])
            case "id":
                see("key", [claim["policy_number"], card["dob"], f"{card['sum_insured']:,}"])
    print({kind: f"{found[kind]}/{n}" for kind, n in total.items()}, missed)
    assert found["key"] == total["key"]
    assert found["amount"] >= total["amount"] - 2
    assert found["item"] >= total["item"] - 2


def extract_one(claim: str) -> tuple[str, list[tuple[str, int, int, bool]], list[str], str | None]:
    pages = []
    for name in FIXTURE[claim]["doc_types"]:
        (page,) = render((CLAIMS / claim / name).read_bytes())
        pages.append(PageInput(name, partial(getattr, page, "image"), ocr.read(page.image)))
    found = extract(FIXTURE[claim]["policy_number"], pages, None).result
    bills = [
        (b.bill_no or "", int(b.line_total), int(b.printed_total or 0), b.amounts_agree)
        for b in found.bills
    ]
    return claim, bills, [i.code for i in found.issues], found.diagnosis


def test_extraction_from_images_with_a_real_second_look() -> None:
    """Includes both claims whose lines do not add up, which OCR has to read twice."""
    claims = ["CLM001", "CLM008", "CLM016", "CLM023", "CLM041", "CLM007", "CLM033", "CLM060"]
    with readers() as pool:
        for claim, bills, issues, diagnosis in pool.map(extract_one, claims):
            bill = FIXTURE[claim]["bill"]
            lines = sum(row["amount"] for row in bill["lines"])
            assert bills == [(bill["bill_no"], lines, bill["printed_total"], True)], claim
            assert issues == [], claim
            assert diagnosis == FIXTURE[claim]["discharge"]["diagnosis"]


def test_saved_words_are_up_to_date(results: list[Result]) -> None:
    """If this fails after changing the OCR, run `python -m tools.save_ocr`."""
    saved = load()
    assert [
        (r.claim, r.name) for r in results if squash(saved[f"{r.claim}/{r.name}"].text) != r.text
    ] == []
