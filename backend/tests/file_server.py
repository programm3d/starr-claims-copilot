"""Serves claim files on localhost. Each pack page is a small picture whose colour is its number,
and `read` gives the words that OCR really found on that page."""

import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self

import numpy as np

from app.extraction import ocr
from app.extraction.files import MAX_FILE_BYTES, Image, to_png
from tests import layouts
from tests.claims import CLAIMS, SAVED

NEW: dict[str, Any] = {
    name.replace(" ", "_"): claim["truth"] for name, claim in layouts.load("D").items()
}
"""Day-care claims of 2027, such as `care_story_4`. Their pages are bill, discharge and id."""
SAVED = SAVED | {
    f"{name.replace(' ', '_')}/{page}": layouts.page_text(saved)
    for name, claim in layouts.load("D").items()
    for page, saved in claim["pages"].items()
}
NAMES = sorted(SAVED)


def picture(name: str) -> bytes:
    number = NAMES.index(name)
    image = np.zeros((20, 30, 3), dtype=np.uint8)
    image[:, :] = (number // 256, number % 256, 77)
    return to_png(image)


def read(image: Image) -> ocr.PageText:
    high, low, mark = (int(v) for v in image[10, 10])
    if mark != 77:
        return ocr.PageText((), 0, 0.0)  # a blank page
    return SAVED[NAMES[high * 256 + low]]


class FileServer:
    """Paths: /CLM001/scan_01.pdf, or /<what goes wrong>/CLM001/scan_01.pdf."""

    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()
        self.redirect_to = ""
        handler = type("Handler", (_Handler,), {"files": self})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> Self:
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(
        self, _t: type[BaseException] | None, _e: BaseException | None, _b: TracebackType | None
    ) -> None:
        self._server.shutdown()
        self._server.server_close()

    def urls(self, claim_id: str) -> list[str]:
        pages = ("bill", "discharge", "id") if claim_id in NEW else CLAIMS[claim_id]["doc_types"]
        return [f"{self.url}/{claim_id}/{name}" for name in pages]


class _Handler(BaseHTTPRequestHandler):
    files: FileServer

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        self.files.hits[path] += 1
        parts = path.strip("/").split("/")
        fault = parts.pop(0) if len(parts) == 3 or len(parts) == 1 else ""
        name = "/".join(parts)
        body = picture(name) if name in SAVED else b"x"
        try:
            self._send(fault, body, first=self.files.hits[path] == 1)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send(self, fault: str, body: bytes, first: bool) -> None:
        if fault == "missing" or (fault == "busy-once" and first):
            self.send_response(404 if fault == "missing" else 503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if fault == "redirect":
            self.send_response(302)
            self.send_header("Location", self.files.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if fault == "text":
            body = b"<html>please sign in</html>"
        if fault == "damaged":
            body = b"\x89PNG\r\n\x1a\n and then nothing useful"
        self.send_response(200)
        if fault == "cut":
            self.send_header("Content-Length", str(len(body) + 100))
        elif fault not in ("huge", "slow"):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if fault == "huge":
            for _ in range(MAX_FILE_BYTES // 2**20 + 2):
                self.wfile.write(b"0" * 2**20)
        elif fault == "slow":
            for _ in range(100):
                self.wfile.write(b"0")
                time.sleep(0.05)
        else:
            self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        return None
