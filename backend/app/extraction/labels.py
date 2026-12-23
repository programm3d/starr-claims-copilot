"""Finds fields in the OCR words by their printed labels and their position. No LLM."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import zip_longest
from statistics import median

import numpy as np

from app.db.models import DocType
from app.extraction import parse
from app.extraction.ocr import Box, PageText, Word
from app.extraction.readings import Found, PageReading, RawLine

NO = r"(?:no|number|#)\.?"
LABELS = {
    "name": r"(?:patient|member|insured)(?: ?name)?|name(?: of (?:the )?patient)?",
    "age": r"age(?: ?/ ?(?:sex|gender))?",
    "birth_date": r"dob|date ?of ?birth",
    "policy_number": rf"policy ?{NO}",
    "admitted": r"(?:date ?of ?)?admi(?:tted|ssion)(?: ?(?:on|date))?",
    "discharged": r"(?:date ?of ?)?discharged?(?: ?(?:on|date))?",
    "diagnosis": r"(?:final |provisional )?diagnosis",
    "procedure": r"procedure(?: ?done)?|treatment",
    "history": r"history",
    "bill_no": rf"(?:bill|invoice) ?{NO}",
    "bill_date": r"(?:bill|invoice) ?date",
    "room": r"room(?: ?type)?",
    "plan": r"plan(?: ?name)?",
    "sum_insured": r"sum ?insured",
    "collected": r"(?:sample ?)?collected(?: ?on)?",
    "": rf"sex|gender|ip ?{NO}|(?:treating )?doctor|gstin|date|course ?in ?hospital|reported",
}
"""The last entry only marks where another value ends."""
ON_PAGE = {
    DocType.BILL: {"name", "age", "policy_number", "admitted", "discharged"}
    | {"bill_no", "bill_date", "room"},
    DocType.DISCHARGE: {"name", "age", "policy_number", "admitted", "discharged"}
    | {"diagnosis", "procedure", "history"},
    DocType.ID: {"name", "policy_number", "birth_date", "plan", "sum_insured"},
    DocType.PRESCRIPTION: {"name"},
    DocType.LAB: {"name", "collected"},
}
_LABEL = re.compile(
    r"(?:(?<=[\t ])|^)(?:"
    + "|".join(f"(?P<{name or 'other'}>{pattern})" for name, pattern in LABELS.items())
    + r") ?(?:[:;]|(?=\t|$))",
    re.IGNORECASE,
)
_AMOUNT = re.compile(rf"(?:rs\.?|₹|inr)? ?{parse.AMOUNT}(?:/-)?", re.IGNORECASE)
_TOTAL = re.compile(
    r"(?:grand|net|bill|final)? ?total(?: ?(?:amount|bill|payable))?", re.IGNORECASE
)
_SUBTOTAL = re.compile(r"sub ?-?total", re.IGNORECASE)
_HEADER = re.compile(r"particulars|description|amount", re.IGNORECASE)


@dataclass(frozen=True)
class _Row:
    """Words side by side on the page. Cells are separated by tabs in `text`."""

    words: tuple[Word, ...]
    starts: tuple[int, ...]
    text: str

    def find(self, start: int, end: int) -> Found:
        """The text between two positions, with the box around its words."""
        inside = [
            w
            for w, at in zip(self.words, self.starts, strict=True)
            if at < end and at + len(w.text) > start
        ]
        text = " ".join(self.text[start:end].split())
        if not inside or not text:
            return Found(text="")
        # Signs such as "@" and "x" are often faint and change nothing; every digit counts.
        telling = [w for w in inside if re.search(r"\d|[^\W\d_]{2}", w.text)]
        boxes = [w.box for w in inside]
        box = Box(
            min(b.left for b in boxes),
            min(b.top for b in boxes),
            max(b.right for b in boxes),
            max(b.bottom for b in boxes),
        )
        return Found(text=text, box=box, confidence=min(w.confidence for w in telling or inside))

    def cells(self) -> Iterator[tuple[int, int, str]]:
        for m in re.finditer(r"[^\t]+", self.text):
            yield m.start(), m.end(), m[0]


def read(page_id: str, page: PageText, doc_type: DocType | None) -> PageReading:
    rows = _rows(page)
    wanted = ON_PAGE.get(doc_type, set()) if doc_type else set()
    fields: dict[str, Found] = {}
    for row in rows:
        labels = list(_LABEL.finditer(row.text))
        for label, following in zip_longest(labels, labels[1:]):
            name = label.lastgroup or ""
            value = row.find(label.end(), following.start() if following else len(row.text))
            if name in wanted and value.text and name not in fields:
                fields[name] = value
    lines: tuple[RawLine, ...] = ()
    if doc_type is DocType.BILL:
        lines, total = _table(rows)
        if total:
            fields["printed_total"] = total
    return PageReading(page_id=page_id, doc_type=doc_type, fields=fields, lines=lines)


def _rows(page: PageText) -> list[_Row]:
    """Groups words by height on the straightened page, so a tilt does not mix up the rows."""
    tilt = np.radians(page.tilt)
    cells: dict[int, list[tuple[float, float, float, Word]]] = {}
    for word in page.words:
        x, y = (word.box.left + word.box.right) / 2, (word.box.top + word.box.bottom) / 2
        size = word.box.bottom - word.box.top
        for _ in range(page.quarter_turns):
            x, y = y, -x
        if page.quarter_turns % 2:
            size = word.box.right - word.box.left
        x, y = x * np.cos(tilt) + y * np.sin(tilt), y * np.cos(tilt) - x * np.sin(tilt)
        cells.setdefault(word.line, []).append((x, y, size, word))
    if not cells:
        return []
    near = 0.45 * median(size for cell in cells.values() for _, _, size, _ in cell)

    grouped: list[list[tuple[float, float, list[Word]]]] = []
    centred = sorted(
        (sum(y for _, y, _, _ in c) / len(c), min(x for x, _, _, _ in c), [w for *_, w in c])
        for c in cells.values()
    )
    for y, x, words in centred:
        if grouped and y - grouped[-1][0][0] <= near:
            grouped[-1].append((y, x, words))
        else:
            grouped.append([(y, x, words)])

    rows = []
    for group in grouped:
        text, row_words, starts = "", [], []
        for _, _, words in sorted(group, key=lambda cell: cell[1]):
            text += "\t" if text else ""
            for number, word in enumerate(words):
                text += " " if number else ""
                starts.append(len(text))
                row_words.append(word)
                text += word.text
        rows.append(_Row(tuple(row_words), tuple(starts), text))
    return rows


def _table(rows: list[_Row]) -> tuple[tuple[RawLine, ...], Found | None]:
    """The lines between the table's heading and its total, and the total."""
    lines: list[RawLine] = []
    start = next((i + 1 for i, r in enumerate(rows) if _is_header(r)), None)
    for row in rows[start or 0 :]:
        amounts = [(a, b) for a, b, text in row.cells() if _AMOUNT.fullmatch(text.strip())]
        first = next(row.cells())[2].strip(" :")
        if _TOTAL.fullmatch(first):
            return tuple(lines), row.find(*amounts[-1]) if amounts else None
        if _SUBTOTAL.match(first) or (start is None and (not amounts or _LABEL.search(row.text))):
            continue
        description = row.find(0, amounts[0][0] if amounts else len(row.text))
        amount = row.find(*amounts[-1]) if amounts else Found(text="")
        lines.append(RawLine(description=description, amount=amount))
    # Without a total there is no end to the table, so rows without an amount are not lines.
    return tuple(line for line in lines if line.amount.text), None


def _is_header(row: _Row) -> bool:
    return bool(_HEADER.match(row.text)) and not re.search(r"\d", row.text)
