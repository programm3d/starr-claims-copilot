import io
import threading
import zlib

import pytest
from PIL import Image

from app.extraction import files
from app.extraction.files import UnreadableFile, render, sniff, to_png


def encoded(
    kind: str, size: tuple[int, int] = (300, 400), pages: int = 1, **options: object
) -> bytes:
    image = Image.new("RGB", size, "white")
    image.paste("black", (0, 0, 50, 50))  # marks the top left corner
    out = io.BytesIO()
    if kind == "PDF":
        options = {"save_all": True, "append_images": [image] * (pages - 1)}
    image.save(out, kind, **options)
    return out.getvalue()


@pytest.mark.parametrize(
    ("kind", "mime"),
    [("PDF", "application/pdf"), ("JPEG", "image/jpeg"), ("PNG", "image/png")],
)
def test_type_comes_from_the_content(kind: str, mime: str) -> None:
    data = encoded(kind)
    assert sniff(data) == mime
    (page,) = render(data)
    assert page.page_no == 1
    assert page.image.shape[2] == 3


def test_every_pdf_page_is_rendered_in_order() -> None:
    assert [p.page_no for p in render(encoded("PDF", pages=3))] == [1, 2, 3]


@pytest.mark.parametrize("kind", ["PDF", "JPEG"])
def test_large_pages_are_scaled_down(kind: str) -> None:
    (page,) = render(encoded(kind, (6000, 3000)))
    height, width, _ = page.image.shape
    assert width == pytest.approx(files.MAX_SIDE, abs=2)
    assert height == pytest.approx(files.MAX_SIDE / 2, abs=2)


def test_phone_rotation_is_undone() -> None:
    exif = Image.Exif()
    exif[274] = 6  # "turn a quarter clockwise to view"
    (page,) = render(encoded("JPEG", exif=exif))
    assert page.image.shape[:2] == (300, 400)
    assert page.image[10, -10].max() < 50  # the marked corner is now top right


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        b"PK\x03\x04zip",
        b"%PDF-1.7 nonsense",
        b"\xff\xd8\xff nonsense",
        b"\x89PNG\r\n\x1a\nnonsense",
        encoded("PNG")[:200],
        encoded("PDF")[:300],
    ],
)
def test_bad_files_are_refused(data: bytes) -> None:
    with pytest.raises(UnreadableFile):
        render(data)


def test_unknown_type_is_named() -> None:
    with pytest.raises(UnreadableFile, match="not a PDF, JPEG or PNG"):
        render(b"PK\x03\x04zip")


def test_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "MAX_PAGES", 2)
    with pytest.raises(UnreadableFile, match="more than 2 pages"):
        render(encoded("PDF", pages=3))
    monkeypatch.setattr(files, "MAX_SOURCE_PIXELS", 1000)
    with pytest.raises(UnreadableFile, match="too large"):
        render(encoded("PNG"))
    monkeypatch.setattr(files, "MAX_FILE_BYTES", 10)
    with pytest.raises(UnreadableFile, match="too large"):
        render(encoded("PNG"))


def test_pdfs_can_be_read_from_several_threads() -> None:
    data, results = encoded("PDF", pages=5), []
    threads = [threading.Thread(target=lambda: results.append(len(render(data)))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [5] * 8


def test_png_is_lossless() -> None:
    (page,) = render(encoded("PNG"))
    (again,) = render(to_png(page.image))
    assert (again.image == page.image).all()


@pytest.mark.parametrize("size", [(1, 3000), (3000, 1), (3000, 60)])
@pytest.mark.parametrize("kind", ["PNG", "PDF"])
def test_shapes_that_break_the_reader_are_refused(kind: str, size: tuple[int, int]) -> None:
    with pytest.raises(UnreadableFile):
        render(encoded(kind, size))


def test_a_dot_is_refused() -> None:
    with pytest.raises(UnreadableFile, match="too small"):
        render(encoded("PNG", (5, 5)))


def test_an_image_that_claims_to_be_enormous_is_refused() -> None:
    data = bytearray(encoded("PNG"))
    data[16:24] = (60_000).to_bytes(4, "big") * 2
    data[29:33] = zlib.crc32(data[12:29]).to_bytes(4, "big")
    with pytest.raises(UnreadableFile, match="too large"):
        render(bytes(data))


def test_any_decoder_error_means_damaged(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_data: bytes) -> None:
        raise RuntimeError("decoder")

    monkeypatch.setattr(files, "_photo", broken)
    with pytest.raises(UnreadableFile, match="damaged"):
        render(encoded("PNG"))
