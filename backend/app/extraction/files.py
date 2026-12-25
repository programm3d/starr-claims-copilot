"""Uploaded files: what they really are, and turning them into page images."""

import io
import threading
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

_PDFIUM = threading.Lock()
"""PDFium is not thread-safe, and the worker runs several jobs at once."""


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
    """Every page, upright, with the longest side at most MAX_SIDE."""
    if len(data) > MAX_FILE_BYTES:
        raise UnreadableFile("the file is too large")
    mime = sniff(data)
    try:
        images = _pdf(data) if mime == "application/pdf" else [_photo(data)]
        return [RenderedPage(number, image) for number, image in enumerate(images, start=1)]
    except UnreadableFile:
        raise
    except (pypdfium2.PdfiumError, OSError, ValueError, SyntaxError) as exc:
        raise UnreadableFile(f"the file is damaged: {type(exc).__name__}") from exc


def _pdf(data: bytes) -> list[Image]:
    images: list[Image] = []
    with _PDFIUM, pypdfium2.PdfDocument(data) as pdf:
        if len(pdf) == 0:
            raise UnreadableFile("the PDF has no pages")
        if len(pdf) > MAX_PAGES:
            raise UnreadableFile(f"the PDF has more than {MAX_PAGES} pages")
        for page in pdf:
            longest = max(page.get_size())
            if longest <= 0:
                raise UnreadableFile("the PDF has an empty page")
            scale = min(DPI / 72, MAX_SIDE / longest)
            photo = page.render(scale=scale).to_pil().convert("RGB")
            images.append(np.array(photo, dtype=np.uint8))
    return images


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
