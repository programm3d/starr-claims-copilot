"""Page images in, one reconciled extraction out."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import cv2
import numpy as np

from app.db.models import DocType
from app.domain.models import Category
from app.extraction import items, labels, ocr, vision
from app.extraction.classify import classify
from app.extraction.files import Image
from app.extraction.readings import PageReading
from app.extraction.reconcile import Extraction, reconcile
from app.llm.base import Llm, LlmError, Reply


@dataclass(frozen=True)
class PageInput:
    page_id: str
    load: Callable[[], Image]
    """Reads the image from its file."""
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
                llm, [(p.page_id, p.load, p.text.quarter_turns, p.text.tilt) for p in pages]
            )
        except LlmError as exc:
            error = str(exc)

    images = {p.page_id: p.load for p in pages}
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
        smooth = cv2.medianBlur(images[page_id](), 3)
        small = cv2.resize(smooth, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA)
        text = ocr.read(np.asarray(small, dtype=np.uint8))
        return labels.read(page_id, text, types[page_id])

    result = reconcile(policy_number, first, by_llm, look_again)
    if llm and not error:  # when it just failed, the claim should not wait for it again
        result, reply = _with_suggestions(result, llm)
        replies += [reply] if reply else []
    return Extracted(result, tuple(replies), error)


def _with_suggestions(found: Extraction, llm: Llm) -> tuple[Extraction, Reply | None]:
    """Types for items that are not on our list. Without an answer they stay `unknown`."""
    lines = [line for bill in found.bills for line in bill.lines]
    unknown = [line.description for line in lines if line.category is Category.UNKNOWN]
    if not unknown:
        return found, None
    try:
        kinds, reply = items.suggest(llm, unknown)
    except LlmError:
        return found, None
    bills = tuple(
        bill.model_copy(
            update={
                "lines": tuple(
                    line.model_copy(update={"category": kind, "suggested": True})
                    if line.category is Category.UNKNOWN and (kind := kinds.get(line.description))
                    else line
                    for line in bill.lines
                )
            }
        )
        for bill in found.bills
    )
    return found.model_copy(update={"bills": bills}), reply
