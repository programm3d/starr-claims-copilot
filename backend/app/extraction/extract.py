"""Page images in, one reconciled extraction out."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

import cv2
import numpy as np

from app.db.models import DocType
from app.extraction import labels, ocr, vision
from app.extraction.classify import classify
from app.extraction.files import Image
from app.extraction.readings import PageReading
from app.extraction.reconcile import Extraction, reconcile
from app.llm.base import Llm, LlmError, Reply


@dataclass(frozen=True)
class PageInput:
    page_id: str
    image: Image
    text: ocr.PageText


@dataclass(frozen=True)
class Extracted:
    result: Extraction
    replies: tuple[Reply, ...]
    llm_error: str | None
    """Why the LLM's reading is missing, for the officer. None if it was used or is off."""

    @property
    def cost_inr(self) -> Decimal:
        return sum((r.cost_inr for r in self.replies if r.cost_inr), Decimal(0))


def extract(policy_number: str, pages: Sequence[PageInput], llm: Llm | None) -> Extracted:
    by_llm: dict[str, PageReading] = {}
    replies: list[Reply] = []
    error = None
    if llm:
        try:
            by_llm, replies = vision.read(
                llm, [(p.page_id, p.image, p.text.quarter_turns, p.text.tilt) for p in pages]
            )
        except LlmError as exc:
            error = str(exc)

    images = {p.page_id: p.image for p in pages}
    types: dict[str, DocType | None] = {}
    first = []
    for page in pages:
        kind = classify(page.text.text)
        seen = by_llm.get(page.page_id)
        types[page.page_id] = labelled_as = kind or (seen.doc_type if seen else None)
        reading = labels.read(page.page_id, page.text, labelled_as)
        first.append(reading.model_copy(update={"doc_type": kind}))

    def look_again(page_id: str) -> PageReading:
        """A smoothed, smaller copy, so that specks do not cause the same mistake twice."""
        smooth = cv2.medianBlur(images[page_id], 3)
        small = cv2.resize(smooth, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA)
        text = ocr.read(np.asarray(small, dtype=np.uint8))
        return labels.read(page_id, text, types[page_id])

    result = reconcile(policy_number, first, by_llm, look_again)
    return Extracted(result, tuple(replies), error)
