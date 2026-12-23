"""Saves the OCR words of every page of the claims pack, so tests can run without the pack.

Run after changing the OCR: python -m tools.save_ocr
"""

import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.extraction import ocr
from app.extraction.files import render

REPO = Path(__file__).parents[2]
CLAIMS = REPO / "1797832538736-starr_claims_v1" / "claims"
SAVED = REPO / "fixtures" / "ocr_words.json.gz"


def read(path: Path) -> dict[str, Any]:
    (page,) = render(path.read_bytes())
    return asdict(ocr.read(page.image))


def load() -> dict[str, ocr.PageText]:
    """Saved pages by `CLM001/scan_01.pdf`."""
    saved = json.loads(gzip.decompress(SAVED.read_bytes()))
    return {
        name: ocr.PageText(
            words=tuple(ocr.Word(t, ocr.Box(*box), c, line) for t, box, c, line in page["words"]),
            quarter_turns=page["quarter_turns"],
            tilt=page["tilt"],
        )
        for name, page in saved.items()
    }


def main() -> None:
    files = sorted(path for path in CLAIMS.rglob("*") if path.is_file())
    with ProcessPoolExecutor(4) as pool:
        pages = list(pool.map(read, files, chunksize=4))
    saved = {}
    for path, page in zip(files, pages, strict=True):
        page["words"] = [[w["text"], w["box"], w["confidence"], w["line"]] for w in page["words"]]
        saved[path.relative_to(CLAIMS).as_posix()] = page
    text = json.dumps(saved, ensure_ascii=False, separators=(",", ":"))
    SAVED.write_bytes(gzip.compress(text.encode(), mtime=0))


if __name__ == "__main__":
    main()
