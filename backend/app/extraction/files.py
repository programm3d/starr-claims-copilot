"""Uploaded files: what they really are, and turning them into page images."""

import io
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
import pypdfium2
from numpy.typing import NDArray
from PIL import Image as Pillow
from PIL import ImageOps

Image = NDArray[np.uint8]
"""Height x width x 3, RGB."""

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_PAGES = 60
MAX_SIDE = 2500
MAX_SOURCE_PIXELS = 80_000_000
DPI = 200

MIN_SIDE = 10
MAX_RATIO = 20
"""A longer strip breaks the OCR engine."""

_ONE_AT_A_TIME = threading.Lock()


class UnreadableFile(Exception):
    """Broken, empty, encrypted, too large, or not a PDF, JPEG or PNG."""


@dataclass(frozen=True)
class RenderedPage:
    page_no: int
    image: Image


def sniff(data: bytes) -> str:
    """MIME type from the content. The name and the declared type are not trusted."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if b"%PDF-" in data[:1024]:
        return "application/pdf"
    raise UnreadableFile("not a PDF, JPEG or PNG")


def render(data: bytes) -> list[RenderedPage]:
    """Every page at once. For claims use `page`: sixty pages take 650 MB."""
    return [RenderedPage(n, page(data, n)) for n in range(1, page_count(data) + 1)]


def page_count(data: bytes) -> int:
    if len(data) > MAX_FILE_BYTES:
        raise UnreadableFile("the file is too large")
    if sniff(data) != "application/pdf":
        return 1
    with _decoding(), pypdfium2.PdfDocument(data) as pdf:
        count = len(pdf)
    if count == 0:
        raise UnreadableFile("the PDF has no pages")
    if count > MAX_PAGES:
        raise UnreadableFile(f"the PDF has more than {MAX_PAGES} pages")
    return count


def page(data: bytes, number: int) -> Image:
    """One page, counted from 1, upright, with the longest side at most MAX_SIDE."""
    is_pdf = sniff(data) == "application/pdf"
    with _decoding():
        image = _pdf_page(data, number) if is_pdf else _photo(data)
    short, long = sorted(image.shape[:2])
    if short < MIN_SIDE or long > MAX_RATIO * short:
        raise UnreadableFile("a page is too small or too narrow to read")
    return image


@contextmanager
def _decoding() -> Iterator[None]:
    """One file at a time: PDFium is not thread-safe, and a large photo needs 500 MB for a moment.

    A file can be made to break a decoder in any way, so every error means "damaged".
    """
    with _ONE_AT_A_TIME:
        try:
            yield
        except UnreadableFile:
            raise
        except Pillow.DecompressionBombError as exc:
            raise UnreadableFile("the image is too large") from exc
        except Exception as exc:
            raise UnreadableFile(f"the file is damaged: {type(exc).__name__}") from exc


def _pdf_page(data: bytes, number: int) -> Image:
    with pypdfium2.PdfDocument(data) as pdf:
        sheet = pdf[number - 1]
        longest = max(sheet.get_size())
        if longest <= 0:
            raise UnreadableFile("the PDF has an empty page")
        photo = sheet.render(scale=min(DPI / 72, MAX_SIDE / longest)).to_pil().convert("RGB")
        return np.array(photo, dtype=np.uint8)


def _photo(data: bytes) -> Image:
    with Pillow.open(io.BytesIO(data)) as photo:
        if photo.width * photo.height > MAX_SOURCE_PIXELS:
            raise UnreadableFile("the image is too large")
        upright = ImageOps.exif_transpose(photo).convert("RGB")
    upright.thumbnail((MAX_SIDE, MAX_SIDE))
    return np.array(upright, dtype=np.uint8)


def to_jpeg(image: Image) -> bytes:
    """For the officer's screen. A scan is ten times smaller this way than as PNG."""
    out = io.BytesIO()
    Pillow.fromarray(image).save(out, "JPEG", quality=85)
    return out.getvalue()


def to_png(image: Image) -> bytes:
    out = io.BytesIO()
    Pillow.fromarray(image).save(out, "PNG")
    return out.getvalue()
