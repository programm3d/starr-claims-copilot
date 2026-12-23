"""Reads the words on a page image, locally, with their positions on the original image.

The page is turned upright and straightened before reading. Boxes are mapped back, so they fit
the image the officer sees.
"""

import os
import re
import threading
import unicodedata
from dataclasses import dataclass
from functools import cached_property
from typing import Any, NamedTuple

import cv2
import numpy as np
from numpy.typing import NDArray

from app.extraction.files import Image

MAX_TILT = 12.0
TILT_STEP = 0.25
LEGIBLE = 0.8

_ENGINE_LOCK = threading.Lock()
"""One engine per process: it needs about 400 MB, one page already uses several cores, and it
keeps state between calls."""
_engine: Any = None


class Box(NamedTuple):
    """Pixels on the original page image."""

    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True)
class Word:
    text: str
    box: Box
    confidence: float
    line: int
    """Words with the same number were found as one piece of text, such as one table cell."""


@dataclass(frozen=True)
class PageText:
    words: tuple[Word, ...]
    quarter_turns: int
    """Counter-clockwise quarter turns that make the page upright."""
    tilt: float
    """Degrees of counter-clockwise turn that make the text level, after the quarter turns."""

    @cached_property
    def lines(self) -> list[str]:
        grouped: dict[int, list[str]] = {}
        for word in self.words:
            grouped.setdefault(word.line, []).append(word.text)
        return [" ".join(words) for words in grouped.values()]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def confidence(self) -> float:
        """Average over characters, 0 to 1. Zero for a page without words."""
        characters = sum(len(w.text) for w in self.words)
        return sum(w.confidence * len(w.text) for w in self.words) / characters if characters else 0


def read(image: Image) -> PageText:
    best, upright = _read_turned(image, 0)
    if upright or not best.words:
        return best
    for turns in (1, 3, 2):
        page, upright = _read_turned(image, turns)
        if upright:
            return page
        best = max(best, page, key=lambda p: p.confidence)
    return best


def tidy(text: str) -> str:
    """Undo two known misreadings: accents on English letters, and `5,300,00` for `5,300.00`."""
    letters = (
        unicodedata.normalize("NFKD", c)[0] if "LATIN" in unicodedata.name(c, "") else c
        for c in text.replace("\N{LATIN SMALL LETTER DOTLESS I}", "i")
    )
    return re.sub(r"(?<=\d),(\d\d)$", r".\1", "".join(letters))


def find_tilt(image: Image) -> float:
    """Degrees to turn the page counter-clockwise so that its text lines become level."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    scale = min(1.0, 1000 / max(gray.shape))
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    # Ink is darker than its surroundings, whatever the lighting or the background colour.
    ink = cv2.adaptiveThreshold(
        cv2.medianBlur(gray, 3), 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 25
    )
    height, width = ink.shape
    ink = ink[height // 11 : height - height // 11, width // 11 : width - width // 11]
    height, width = ink.shape

    def sharpness(angle: float) -> float:
        turn = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
        rows = cv2.warpAffine(ink, turn, (width, height)).sum(axis=1, dtype=np.float64)
        return float((np.diff(rows) ** 2).sum())

    angles = np.arange(-MAX_TILT, MAX_TILT + TILT_STEP, TILT_STEP)
    # Between equal scores (a blank page) prefer the smallest turn.
    return float(max(angles, key=lambda a: (sharpness(a), -abs(a))))


def _read_turned(image: Image, turns: int) -> tuple[PageText, bool]:
    turned = np.ascontiguousarray(np.rot90(image, turns))
    tilt = find_tilt(turned)
    straight, to_straight = _straighten(turned, tilt)
    to_original = np.linalg.inv(to_straight @ _quarter_turns(image.shape[1], image.shape[0], turns))
    height, width = image.shape[:2]

    words: list[Word] = []
    wide = tall = 0
    found = _recognise(straight)
    for number, (corners, parts) in enumerate(found):
        # Sideways text can be read well too, so the direction on the page has to be checked.
        across, down = np.ptp(corners, axis=0)
        characters = sum(len(text) for text, _, _ in parts)
        if characters >= 4:
            wide, tall = wide + (across > down) * characters, tall + (across <= down) * characters
        for text, confidence, quad in parts:
            if cleaned := tidy(text.strip()):
                points = np.c_[np.asarray(quad, dtype=np.float64), np.ones(4)] @ to_original.T
                left, top = np.clip(points[:, :2].min(axis=0), 0, (width, height))
                right, bottom = np.clip(points[:, :2].max(axis=0), 0, (width, height))
                box = Box(round(left), round(top), round(right), round(bottom))
                words.append(Word(cleaned, box, round(float(confidence), 3), number))
    page = PageText(tuple(words), turns, tilt + _slope([corners for corners, _ in found]))
    return page, wide > tall and page.confidence >= LEGIBLE


def _slope(boxes: list[NDArray[np.float64]]) -> float:
    """Degrees by which the found lines still slope: on photos of cards, frames hide the tilt."""
    edges = [box[1] - box[0] for box in boxes]
    long = [(dx, dy) for dx, dy in edges if dx > 100 and abs(dy) < dx / 3]
    return float(np.degrees(np.arctan(np.median([dy / dx for dx, dy in long])))) if long else 0.0


def _quarter_turns(width: int, height: int, turns: int) -> NDArray[np.float64]:
    matrix = np.eye(3)
    for _ in range(turns):
        matrix = np.array([[0, 1, 0], [-1, 0, width - 1], [0, 0, 1]], dtype=np.float64) @ matrix
        width, height = height, width
    return matrix


def _straighten(image: Image, angle: float) -> tuple[Image, NDArray[np.float64]]:
    """The turned image, large enough to keep every corner, and the matrix that made it."""
    height, width = image.shape[:2]
    matrix = np.vstack([cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1), [0, 0, 1]])
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_width, new_height = round(width * cos + height * sin), round(width * sin + height * cos)
    matrix[0, 2] += (new_width - width) / 2
    matrix[1, 2] += (new_height - height) / 2
    straight = cv2.warpAffine(
        image,
        matrix[:2],
        (new_width, new_height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    return np.asarray(straight, dtype=np.uint8), matrix


def _recognise(image: Image) -> list[tuple[NDArray[np.float64], list[Any]]]:
    """Each piece of text: its four corners, then (text, confidence, corners) per word."""
    global _engine
    with _ENGINE_LOCK:
        if _engine is None:
            # Data stays in India: unless this is set first, the runtime reports usage abroad.
            os.environ["ORT_DISABLE_TELEMETRY"] = "1"
            from rapidocr import RapidOCR  # slow to import, and only the worker needs it

            _engine = RapidOCR(
                params={
                    "Global.log_level": "error",
                    "Global.use_cls": False,
                    "Det.limit_side_len": 960,
                    "Det.limit_type": "max",
                    # One piece at a time, with little padding: faster, less memory, same accuracy.
                    "Rec.rec_batch_num": 1,
                    "Rec.rec_img_shape": [3, 48, 160],
                    "EngineConfig.onnxruntime.intra_op_num_threads": min(
                        4, len(os.sched_getaffinity(0))
                    ),
                }
            )
        result = _engine(cv2.cvtColor(image, cv2.COLOR_RGB2BGR), return_word_box=True)
    if result.boxes is None:
        return []
    boxes = [np.asarray(box, dtype=np.float64) for box in result.boxes]
    return [
        (box, [part for part in parts if part[2] is not None])
        for box, parts in zip(boxes, result.word_results, strict=True)
    ]
