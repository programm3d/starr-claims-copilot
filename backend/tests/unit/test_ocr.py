"""The reader on pages drawn here, so it runs anywhere. The real scans are in tests/pack."""

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image as Pillow
from PIL import ImageDraw, ImageFont

from app.db.models import DocType
from app.extraction import ocr
from app.extraction.classify import classify
from app.extraction.files import Image

LINES = [
    ("Sunrise Hospital", ""),
    ("FINAL BILL / INVOICE", ""),
    ("Bill No:", "SUN/2026/64153"),
    ("Policy No:", "STH2400962"),
    ("Admitted:", "2026-10-14"),
    ("Particulars", "Amount"),
    ("Room rent", "42,000.00"),
    ("Pharmacy", "7,350.00"),
    ("TOTAL", "49,350.00"),
]


def draw(tilt: float = 0, turns: int = 0) -> tuple[Image, dict[str, tuple[float, float]]]:
    """A page, and where the centre of each value is on it."""
    width, height = 1240, 1754
    page = Pillow.new("RGB", (width, height), "white")
    pen, font = ImageDraw.Draw(page), ImageFont.load_default(30)
    centres: dict[str, tuple[float, float]] = {}
    for row, (label, value) in enumerate(LINES):
        line = 200 + row * 70
        pen.text((160, line), label, "black", font)
        if value:
            pen.text((700, line), value, "black", font)
            left, top, right, bottom = pen.textbbox((700, line), value, font)
            centres[value] = ((left + right) / 2, (top + bottom) / 2)
    image = np.array(page.rotate(tilt, Pillow.Resampling.BICUBIC, fillcolor="white"))
    angle = np.radians(tilt)
    for value, (x, y) in centres.items():
        dx, dy = x - width / 2, y - height / 2
        x = width / 2 + dx * np.cos(angle) + dy * np.sin(angle)
        y = height / 2 - dx * np.sin(angle) + dy * np.cos(angle)
        across, down = width, height
        for _ in range(turns):
            x, y, across, down = y, across - 1 - x, down, across
        centres[value] = (x, y)
    return np.ascontiguousarray(np.rot90(image, turns)), centres


@pytest.mark.parametrize(("tilt", "turns"), [(0, 0), (7, 0), (-7, 0), (2, 1), (0, 2), (-2, 3)])
def test_tilted_and_turned_pages(tilt: float, turns: int) -> None:
    image, centres = draw(tilt, turns)
    page = ocr.read(image)
    assert page.quarter_turns == (4 - turns) % 4
    assert page.tilt == pytest.approx(-tilt, abs=0.5)
    assert classify(page.text) is DocType.BILL
    assert page.confidence > 0.9
    for value, (x, y) in centres.items():
        (word,) = [w for w in page.words if w.text == value]
        assert word.box.left < x < word.box.right
        assert word.box.top < y < word.box.bottom
        assert (word.box.left + word.box.right) / 2 == pytest.approx(x, abs=15)
        assert (word.box.top + word.box.bottom) / 2 == pytest.approx(y, abs=15)


@pytest.mark.parametrize("shade", [0, 128, 255])
def test_blank_page_has_no_words(shade: int) -> None:
    page = ocr.read(np.full((1200, 900, 3), shade, np.uint8))
    assert page.words == ()
    assert page.text == ""
    assert page.confidence == 0
    assert page.tilt == 0


def test_tiny_image_does_not_crash() -> None:
    assert ocr.read(np.full((1, 1, 3), 255, np.uint8)).words == ()


@pytest.mark.parametrize(
    ("read", "meant"),
    [
        ("5,300,00", "5,300.00"),
        ("400,00", "400.00"),
        ("5,300.00", "5,300.00"),
        ("1,20,000", "1,20,000"),
        ("12,300", "12,300"),
        ("Pneumon\N{LATIN SMALL LETTER DOTLESS I}a", "Pneumonia"),
        ("Joshí", "Joshi"),
        ("नमस्ते", "नमस्ते"),
        ("₹500", "₹500"),
    ],
)
def test_tidy(read: str, meant: str) -> None:
    assert ocr.tidy(read) == meant


def test_misreadings_are_tidied_on_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    corners = np.array([[10, 10], [90, 10], [90, 30], [10, 30]], dtype=np.float64)
    found = [(corners, [("5,300,00", 0.9, corners.tolist())])]
    monkeypatch.setattr(ocr, "_recognise", lambda _: found)
    assert ocr.read(np.full((100, 100, 3), 255, np.uint8)).text == "5,300.00"


@pytest.mark.parametrize("angle", [10, -10])
def test_straightening_keeps_the_corners(angle: float) -> None:
    straight, matrix = ocr._straighten(np.zeros((400, 300, 3), np.uint8), angle)
    for corner in ((0, 0), (300, 0), (0, 400), (300, 400)):
        x, y, _ = matrix @ (*corner, 1)
        assert -1 <= x <= straight.shape[1] + 1
        assert -1 <= y <= straight.shape[0] + 1


def test_the_ocr_runtime_reports_nothing(tmp_path: Path) -> None:
    """Even without the setting in the image. A device ID in the home folder means it is on."""
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    code = (
        "import numpy as np; from app.extraction import ocr;"
        "ocr.read(np.full((99, 99, 3), 255, np.uint8))"
    )
    env |= {"HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path)}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)  # noqa: S603
    assert list(tmp_path.rglob("*")) == []
