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
CELL = r"(?<![^\t])"
"""Start of a cell: for short words that are also part of other labels, such as `Doctor Name`."""
DATE_OF = r"(?:date|dt\.?)(?: ?(?:&|and|/) ?time)? ?(?:of)? ?"
ON = r"(?: ?(?:on|date|dt\.?))?(?: ?(?:&|and|/) ?time)?"
LABELS = {
    "name": r"(?:patient|pt\.?|member|insured)(?:'?s)?(?: ?name)?"
    rf"|name of (?:the )?(?:patient|insured|member)|{CELL}name",
    "age": r"age(?: ?/ ?(?:sex|gender))?",
    "birth_date": r"dob|d\.o\.b\.?|date ?of ?birth",
    "policy_number": rf"policy ?{NO}",
    "admitted": rf"(?:{DATE_OF})?adm(?:itted|ission|n?\.?(?= ?(?:date|dt|on))){ON}|d\.?o\.?a\.?",
    "discharged": rf"(?:{DATE_OF})?dis(?:charged?|(?:ch?)?\.?(?= ?(?:date|dt|on))){ON}"
    r"|d\.?o\.?d\.?",
    "diagnosis": r"diagnosis(?: ?(?:at|on) ?(?:discharge|admission))?|dx",
    "procedure": r"(?:procedure|surgery|operation)(?: ?(?:done|performed))?|treatment(?: ?given)?",
    "history": r"history",
    "bill_no": rf"(?:bill|invoice|receipt) ?{NO}",
    "bill_date": r"(?:bill|invoice|receipt) ?date",
    "rate": r"(?:room|bed|ward) ?(?:rate|tariff)(?: ?(?:/|per) ?day)?"
    r"|(?:room|bed|ward) ?(?:rent|charges?) ?(?:/|per) ?day"
    r"|(?:rate|tariff|rent|charges?) ?(?:/|per) ?day",
    "days": rf"(?:{NO} ?of ?|total )?days(?: ?(?:of ?stay|stayed))?|length ?of ?stay",
    "room": r"(?:room|ward|bed|accommodation)(?: ?/ ?(?:room|ward|bed))?"
    r"(?: ?(?:type|category|class))?",
    "plan": r"plan(?: ?name)?",
    "sum_insured": r"sum ?insured",
    "collected": r"(?:sample ?)?collected(?: ?on)?",
    "": rf"sex|gender|(?:ip|uhid|mrn?|reg(?:istration)?|bed|room) ?{NO}|gstin|reported"
    r"|(?:treating |attending )?(?:doctor|consultant)(?: ?name)?|course ?in ?(?:the ?)?hospital"
    rf"|{CELL}date|address|phone|mobile|department|speciality",
}
"""The last entry only marks where another value ends."""
ON_PAGE = {
    DocType.BILL: {"name", "age", "policy_number", "admitted", "discharged"}
    | {"bill_no", "bill_date", "room", "rate", "days"},
    DocType.DISCHARGE: {"name", "age", "policy_number", "admitted", "discharged"}
    | {"diagnosis", "procedure", "history"},
    DocType.ID: {"name", "policy_number", "birth_date", "plan", "sum_insured"},
    DocType.PRESCRIPTION: {"name"},
    DocType.LAB: {"name", "collected"},
}
_LABEL = re.compile(
    r"(?:(?<=[\t ])|^)(?:"
    + "|".join(f"(?P<{name or 'other'}>{pattern})" for name, pattern in LABELS.items())
    + r") ?(?:[:;]|[-\N{EN DASH}] |(?=\t|$))",
    re.IGNORECASE,
)
# The rupee sign is often read as some other sign, and then the digits may be spaced out.
_AMOUNT = re.compile(
    rf"(?:rs\.?|inr|[^\w\s.,()-]|[^\W\d_a-z])? ?{parse.AMOUNT}(?:/-)?", re.IGNORECASE
)
_END = (
    r"(?:total|payable|amount|bill|net|gross|grand|final|overall|hospital|invoice|charges|due"
    r"|rs|inr)"
)
_TOTAL = re.compile(rf"(?=.*(?:total|payable|(?:net|gross|final|bill) .*amount)){_END}(?: {_END})*")
_SUBTOTAL = re.compile(r"sub ?total|gross (?:total|amount|bill|charges).*|total before .*")
_ADJUSTMENT = re.compile(
    r"(?:total |less )*(?:discount|concession|advance|deposit|round|[cs]?gst|igst|tax|paid|received"
    r"|refund|co ?pay|tds|balance|outstanding|due)\b.*|less\b.*"
)
_ITEM_HEAD = re.compile(r"particular|description|item|service|details|charge ?head", re.IGNORECASE)
_AMOUNT_HEAD = re.compile(r"amount|amt|charges|total|value|price|rs\b|inr|₹", re.IGNORECASE)
_ROOM_LINE = re.compile(r"room|\bicu\b|\bbed\b|\bward\b", re.IGNORECASE)
_NUMBERING = re.compile(rf"(?:\d{{1,3}}[.)]?\s+|{parse.DATE}\s+)+", re.IGNORECASE)
_HOSPITAL = re.compile(
    r"hospital|clinic|nursing ?home|cent(?:re|er)\b|medical|health ?care|institute|infirmary",
    re.IGNORECASE,
)
_NOT_HOSPITAL = re.compile(
    r"bill|invoice|receipt|statement|particular|charges|patient|insurance", re.IGNORECASE
)
_AFTER_PLACE = re.compile(
    r"\s*(?:\||\t|gstin|\bph(?:one)?\b|\btel\b|\bmob|\bemail\b|\bdate\b).*", re.IGNORECASE
)
_STORY = {
    "admitted": rf"admitted\b[^.]{{0,60}}?\b(?:on|from) ({parse.DATE})",
    "discharged": rf"discharged\b[^.]{{0,60}}?\bon ({parse.DATE})",
    "diagnosis": r"diagnos(?:is|ed)(?: was| is| of| as| with| to have)* ([a-z][^.,;:]{3,80}?)"
    r"(?= ?\(|[.,;]| and was\b)",
    "day_care": r"(?<!\bnot )(?<!\bnot a )(?<!\bnot as )(?<!\bnon )(?<!\bnon-)"
    r"\b(day ?[-\N{EN DASH}]? ?care)\b",
}
"""For summaries written in sentences. Used only when no label gives the value.
`day_care` is only ever found this way: the words count wherever they are in the summary."""


@dataclass(frozen=True)
class _Row:
    """Words side by side on the page. Cells are separated by tabs in `text`."""

    words: tuple[Word, ...]
    starts: tuple[int, ...]
    text: str
    spans: tuple[tuple[float, float], ...]
    """Left and right end of each word along the straightened row."""

    def span(self, start: int, end: int) -> tuple[float, float]:
        inside = [
            span
            for w, at, span in zip(self.words, self.starts, self.spans, strict=True)
            if at < end and at + len(w.text) > start
        ]
        return min(a for a, _ in inside), max(b for _, b in inside)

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
    for name, value in _labelled(rows):
        if name in wanted and value.text and name not in fields:
            fields[name] = value
    if doc_type is DocType.DISCHARGE:
        for name, value in _told(rows):
            fields.setdefault(name, value)
    lines: tuple[RawLine, ...] = ()
    rate = days = None
    adjustments: tuple[Found, ...] = ()
    if doc_type is DocType.BILL:
        if hospital := _hospital(rows):
            fields["hospital"] = hospital
        table = _table(rows)
        lines, adjustments = table.lines, table.adjustments
        if table.total:
            fields["printed_total"] = table.total
        rate = fields.pop("rate", None) or table.rate
        days = fields.pop("days", None) or table.days
        if (room := fields.get("room")) and not parse.rooms(room.text):
            fields["room"] = _whole_room(room, rate, days, table.rent, _nights(fields))
    return PageReading(
        page_id=page_id,
        doc_type=doc_type,
        fields=fields,
        lines=lines,
        room_rate=rate,
        room_days=days,
        adjustments=adjustments,
    )


def _hospital(rows: list[_Row]) -> Found | None:
    """The name at the top of the bill, with the place under it: names alone are not unique."""
    for row, below in zip_longest(rows[:4], rows[1:5]):
        if row and _HOSPITAL.search(row.text) and not _NOT_HOSPITAL.search(row.text):
            name = row.find(0, len(row.text))
            place = _AFTER_PLACE.sub("", below.text) if below else ""
            if not below or not place or _LABEL.search(place) or _NOT_HOSPITAL.search(place):
                return name
            under = below.find(0, len(place))
            text, sure = f"{name.text}, {under.text}", min(name.confidence, under.confidence)
            return Found(text=text, box=name.box, confidence=sure)
    return None


def _labelled(rows: list[_Row]) -> Iterator[tuple[str, Found]]:
    """Values beside their label, or below it."""
    for row, below in zip_longest(rows, rows[1:]):
        labels = list(_LABEL.finditer(row.text))
        if below and _only_labels(row) and not _only_labels(below):
            for start, end, _ in row.cells():
                label = _LABEL.match(row.text, start, end)
                if label and (cell := _cell_under(below, *row.span(start, end))):
                    yield label.lastgroup or "", below.find(*cell)
            continue
        for label, following in zip_longest(labels, labels[1:]):
            end = following.start() if following else len(row.text)
            start = label.end()
            while start < end and row.text[start] in "\t :;-\N{EN DASH}":
                start += 1
            yield label.lastgroup or "", row.find(start, end)


def _only_labels(row: _Row) -> bool:
    cells = [text for _, _, text in row.cells()]
    known = [text for text in cells if (m := _LABEL.match(text)) and m.end() == len(text)]
    return 2 * len(known) > len(cells)


def _cell_under(row: _Row, left: float, right: float) -> tuple[int, int] | None:
    """The cell that starts closest to where the label starts."""
    cells = [(abs(row.span(a, b)[0] - left), a, b) for a, b, _ in row.cells()]
    gap, start, end = min(cells)
    return (start, end) if gap < max(right - left, 60) else None


def _told(rows: list[_Row]) -> Iterator[tuple[str, Found]]:
    words: list[Word] = []
    spans: list[tuple[float, float]] = []
    starts: list[int] = []
    text = ""
    for row in rows:
        text += " " if text else ""
        words += row.words
        spans += row.spans
        starts += [len(text) + at for at in row.starts]
        text += row.text.replace("\t", " ")
    page = _Row(tuple(words), tuple(starts), text, tuple(spans))
    for name, pattern in _STORY.items():
        if m := re.search(pattern, text, re.IGNORECASE):
            yield name, page.find(*m.span(1))


def _whole_room(
    room: Found, rate: Found | None, days: Found | None, rent: Found | None, nights: int | None
) -> Found:
    """Type, rate and days printed apart, in the form used when they are printed together."""
    parts = [room, *(part for part in (rate, days) if part)]
    per_day = parse.amount(rate.text) if rate else None
    if per_day is None and (m := re.search(rf"({parse.AMOUNT}) ?/ ?day", room.text)):
        per_day = parse.amount(m[1])
    stay = parse.days(days.text) if days else None
    if stay is None and rent:
        # OCR often misses a lone digit. The dates give it, if rate and rent agree with them below.
        stay = nights
    if not per_day or not stay or (rent and parse.amount(rent.text) != per_day * stay):
        return room  # not enough was read, or it does not fit the rent: leave it to an officer
    text = f"{room.text.split('@')[0].strip()} @ {per_day}/day x {stay}"
    return Found(text=text, box=room.box, confidence=min(part.confidence for part in parts))


def _nights(fields: dict[str, Found]) -> int | None:
    admitted, discharged = (
        parse.day(fields[name].text) if name in fields else None
        for name in ("admitted", "discharged")
    )
    return (discharged - admitted).days if admitted and discharged else None


def _rows(page: PageText) -> list[_Row]:
    """Groups words by height on the straightened page, so a tilt does not mix up the rows."""
    tilt = np.radians(page.tilt)
    cells: dict[int, list[tuple[float, float, float, Word]]] = {}
    spans: dict[Word, tuple[float, float]] = {}
    for word in page.words:
        x, y = (word.box.left + word.box.right) / 2, (word.box.top + word.box.bottom) / 2
        size, width = word.box.bottom - word.box.top, word.box.right - word.box.left
        for _ in range(page.quarter_turns):
            x, y = y, -x
        if page.quarter_turns % 2:
            size, width = width, size
        x, y = x * np.cos(tilt) + y * np.sin(tilt), y * np.cos(tilt) - x * np.sin(tilt)
        spans[word] = (x - width / 2, x + width / 2)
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
        rows.append(_Row(tuple(row_words), tuple(starts), text, tuple(spans[w] for w in row_words)))
    return rows


@dataclass(frozen=True)
class _Table:
    lines: tuple[RawLine, ...]
    total: Found | None
    rate: Found | None = None
    days: Found | None = None
    rent: Found | None = None
    """Rate, quantity and amount of the only room rent line, when they are in the table."""
    adjustments: tuple[Found, ...] = ()


def _table(rows: list[_Row]) -> _Table:
    """The lines between the table's heading and its total, and the total."""
    start = next((i + 1 for i, r in enumerate(rows) if _is_header(r)), None)
    kept: list[tuple[_Row, tuple[int, int], list[tuple[int, int]]]] = []
    subtotals: list[Found] = []
    total = None
    adjustments: list[Found] = []
    for row in rows[start or 0 :]:
        item = _item_cell(row)
        numbers = [
            (a, b) for a, b, text in row.cells() if _AMOUNT.fullmatch(parse.close_up(text.strip()))
        ]
        numbers = [cell for cell in numbers if item is None or cell[0] > item[0]]
        if item is None:
            if start is not None and numbers:
                kept.append((row, (0, 0), numbers))  # an amount whose name was not read
            continue
        label = " ".join(re.findall(r"[a-z]+", row.text[slice(*item)].lower()))
        amount = row.find(*numbers[-1]) if numbers else None
        if _SUBTOTAL.fullmatch(label):
            subtotals += [amount] if amount else []
        elif _ADJUSTMENT.fullmatch(label):
            if not amount or parse.amount(amount.text) != 0:
                adjustments.append(amount or Found(text=""))
        elif _TOTAL.fullmatch(label):
            total = amount
            break
        elif start is not None or (numbers and not _LABEL.search(row.text)):
            kept.append((row, item, numbers))
    else:
        # Without a total there is no end to the table, so rows without an amount are not lines.
        kept = [line for line in kept if line[2]]
    if adjustments or total is None:
        # After a discount or tax only the figure before it can equal the sum of the lines.
        total = subtotals[0] if len(subtotals) == 1 else None

    columns = [row.span(*numbers[-1]) for row, _, numbers in kept if numbers]
    left, right = (median(ends) for ends in zip(*columns, strict=True)) if columns else (0, 0)
    lines, rents = [], []
    for row, item, numbers in kept:
        amount = Found(text="")
        if numbers:
            a, b = row.span(*numbers[-1])
            # If the last column was not read, do not take the rate for the amount.
            if a <= right and b >= left:
                amount = row.find(*numbers[-1])
        lines.append(RawLine(description=row.find(*item), amount=amount))
        if amount.text and _ROOM_LINE.search(row.text[slice(*item)]):
            rents.append((amount, [row.find(*cell) for cell in numbers[:-1]]))
    if len(rents) != 1:
        return _Table(tuple(lines), total, adjustments=tuple(adjustments))
    rent, before = rents[0]
    rate = before[-1] if before else None
    days = before[-2] if len(before) > 1 else None
    if rate and not days and rate.text.isdigit() and len(rate.text) < 3:
        rate, days = None, rate
    return _Table(tuple(lines), total, rate, days, rent, tuple(adjustments))


def _item_cell(row: _Row) -> tuple[int, int] | None:
    """The first cell with a word in it, without row numbers and dates."""
    for start, end, text in row.cells():
        if m := _NUMBERING.match(text):
            start += m.end()
        rest = row.text[start:end]
        if re.search(r"[^\W\d_]{2}", rest) and not re.fullmatch(
            rf"{parse.DATE}|\w*\d{{3,}}\w*|{_AMOUNT.pattern}", parse.close_up(rest), re.IGNORECASE
        ):
            return start, end
    return None


def _is_header(row: _Row) -> bool:
    if re.search(r"\d", row.text):
        return False
    if re.match(r"(?i)particulars|description", row.text):
        return True
    item, amounts = _ITEM_HEAD.search(row.text), list(_AMOUNT_HEAD.finditer(row.text))
    return bool(item and amounts and "\t" in row.text[item.end() - 1 : amounts[-1].start() + 1])
