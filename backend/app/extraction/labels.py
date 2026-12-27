"""Finds fields in the OCR words by their printed labels and their position. No LLM."""

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import zip_longest
from statistics import median

import numpy as np

from app.db.models import DocType
from app.domain.models import Category
from app.extraction import parse
from app.extraction.ocr import Box, PageText, Word
from app.extraction.readings import Found, PageReading, RawLine
from app.rules.catalog import item_category

NO = r"(?:no|number|#)\.?"
CELL = r"(?<![^\t])"
"""Start of a cell: for short words that are also part of other labels, such as `Doctor Name`."""
A_DATE = rf"(?=[:;\s]*{parse.DATE})"
DATE_OF = r"(?:date|dt\.?)(?: ?(?:&|and|/) ?time)? ?(?:of)? ?"
ON = r"(?: ?(?:on|date|dt\.?))?(?: ?(?:&|and|/) ?time)?"
LABELS = {
    "name": r"(?:(?:in-?)?patient|pt\.?|member|insured|guest|beneficiary)(?:'?s)?"
    r"(?: ?(?:(?:full ?)?name|details))?"
    rf"|name of (?:the )?(?:insured )?(?:(?:in-?)?patient|insured|member)|{CELL}name",
    "age": r"age(?: ?/ ?(?:sex|gender))?",
    "birth_date": r"dob|d\.o\.b\.?|date ?of ?birth",
    "policy_number": rf"policy ?{NO}",
    "admitted": rf"(?:{DATE_OF})?adm(?:itted|ission|n?\.?(?= ?(?:date|dt|on))){ON}|d\.?o\.?a\.?"
    rf"|{DATE_OF}adm\.?|check ?-? ?in|{CELL}from{A_DATE}",
    "discharged": rf"(?<!after )(?:{DATE_OF})?dis(?:charged?|(?:ch?)?\.?(?= ?(?:date|dt|on))){ON}"
    rf"|d\.?o\.?d\.?|{DATE_OF}dis(?:ch?)?\.?|check ?-? ?out|{CELL}to{A_DATE}",
    "first_diagnosis": r"(?:provisional|admi(?:ssion|tting)|initial|referral) ?diagnosis"
    r"|diagnosis ?(?:at|on) ?admission",
    "diagnosis": r"(?:(?:final|principal|primary|main|discharge|clinical) ?)?"
    r"(?:diag(?:nos(?:is|ed)|n)?\.?(?: ?(?:at|on) ?discharge| ?as| ?with)?|dx)"
    r"|nature of (?:illness|disease|ailment)",
    "procedure": r"(?:procedure|surgery|operation)(?: ?(?:done|performed))?|treatment(?: ?given)?",
    "history": r"history",
    "bill_no": rf"(?:bill|invoice|receipt|statement|document) ?(?:ref\.? ?)?{NO}",
    "bill_date": r"(?:bill|invoice|receipt|statement|document) ?date",
    "rate": r"(?:room|bed|ward) ?(?:rate|tariff)(?: ?(?:/|per) ?day)?"
    r"|(?:room|bed|ward) ?(?:rent|charges?) ?(?:/|per) ?day"
    r"|(?:rate|tariff|rent|charges?) ?(?:/|per) ?day",
    "days": rf"(?:{NO} ?of ?|total )?days"
    r"(?: ?(?:of ?stay|stayed|in ?(?:the ?)?(?:ward|room|hospital)))?|length ?of ?stay|los",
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
    | {"diagnosis", "first_diagnosis", "procedure", "history"},
    DocType.ID: {"name", "policy_number", "birth_date", "plan", "sum_insured"},
    DocType.PRESCRIPTION: {"name"},
    DocType.LAB: {"name", "collected"},
}
_LABEL = re.compile(
    r"(?:(?<=[\t ])|^)(?:"
    + "|".join(f"(?P<{name or 'other'}>{pattern})" for name, pattern in LABELS.items())
    + r") ?(?:\([^()\t]{1,20}\) ?)?(?:[:;]|[-\N{EN DASH}](?=[ \d])|(?=\t|$))",
    re.IGNORECASE,
)
# The rupee sign is often read as some other sign, and then the digits may be spaced out.
_AMOUNT = re.compile(
    rf"(?:rs\.?|inr|[^\w\s.,()-]|[^\W\d_a-z])? ?{parse.AMOUNT}(?:/-)?", re.IGNORECASE
)
_END = (
    r"(?:total|tot|payable|amount|amt|value|bill|nett?|gross|grand|final|overall"
    r"|aggregate|hospital|invoice|charges|due|in|rupees|rs|inr)"
)
_TOTAL = re.compile(
    r"(?=.*(?:tot(?:al)?\b|payable|aggregate|(?:nett?|gross|final|bill) .*(?:amount|amt|value)))"
    rf"{_END}(?: {_END})*"
)
_SUBTOTAL = re.compile(
    r"sub ?total|gross(?: (?:total|amount|bill|charges).*)?|total before .*"
    r"|taxable (?:value|amount)"
)
_ADJUSTMENT = re.compile(
    r"(?:total |less )*(?:discount|concession|advance|deposit|round|[cs]?gst|igst|tax|paid|received"
    r"|refund|co ?pay|tds|bal|balance|outstanding|due)\b.*|less\b.*"
    r"|(?:[a-z]+ ){1,2}(?:discount|concession|rebate)"
)
_PART_OF_LABEL = {
    "admitted": re.compile(
        r"\badm|hospitali[sz]|^in\b|^stay from|\bin (?:date|time)", re.IGNORECASE
    ),
    "discharged": re.compile(
        r"^(?!.*after).*\bdis(?:c|ch.*)?\b|^out\b|^stay (?:up ?)?to|\bout (?:date|time)",
        re.IGNORECASE,
    ),
}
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
    y: float = 0
    size: float = 0
    """Height of the row's middle on the straightened page, and the usual height of a word."""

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
    for name, value in _dates_by_part_of_label(rows):
        if name in wanted:
            fields.setdefault(name, value)
    if doc_type is DocType.DISCHARGE:
        for name, value in _told(rows):
            fields.setdefault(name, value)
        if guess := fields.pop("first_diagnosis", None):
            fields.setdefault("diagnosis", guess)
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
        if "room" not in fields and (stay := _room_by_form(rows)):
            fields["room"] = stay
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


def _dates_by_part_of_label(rows: list[_Row]) -> Iterator[tuple[str, Found]]:
    """For labels such as `In Date` or `Date of Hospitalisation`, beside the date or above it."""
    for above, row in zip([None, *rows], rows, strict=False):
        end = 0
        for m in re.finditer(parse.DATE, row.text, re.IGNORECASE):
            label = row.text[end : m.start()].strip("\t :;-\N{EN DASH}").split("\t")[-1]
            end = m.end()
            if not re.search(r"[a-z]{2}", label, re.IGNORECASE):
                if not above or not (cell := _cell_under(above, *row.span(*m.span()))):
                    continue
                label = above.text[slice(*cell)]
            kinds = [name for name, words in _PART_OF_LABEL.items() if words.search(label)]
            if len(kinds) == 1 and len(label) <= 30 and not re.search(r"\d{2}", label):
                yield kinds[0], row.find(*m.span())


def _room_by_form(rows: list[_Row]) -> Found | None:
    """`ICU @ Rs 14,000/day x 4`, whatever its label."""
    for row in rows:
        for start, end, cell in row.cells():
            start += cell.rfind(":", 0, cell.find("@") + 1) + 1
            if "@" in cell and parse.rooms(row.text[start:end]):
                return row.find(start, end)
    return None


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
            under = [
                (label.lastgroup or "", cell)
                for start, end, _ in row.cells()
                if (label := _LABEL.match(row.text, start, end))
                and (cell := _cell_under(below, *row.span(start, end)))
            ]
            if not any(_is_label(below.text[slice(*cell)]) for _, cell in under):
                yield from ((name, below.find(*cell)) for name, cell in under)
                continue
        for label, following in zip_longest(labels, labels[1:]):
            end = following.start() if following else len(row.text)
            start = label.end()
            while start < end and row.text[start] in "\t :;-\N{EN DASH}":
                start += 1
            yield label.lastgroup or "", row.find(start, end)


def _is_label(text: str) -> bool:
    return bool((m := _LABEL.match(text)) and m.end() == len(text))


def _only_labels(row: _Row) -> bool:
    cells = [text for _, _, text in row.cells()]
    known = [
        text
        for text in cells
        if _is_label(text)
        or re.fullmatch(r"(?:in|out|adm\w*|dis\w*) ?(?:date|time)", text.strip(), re.IGNORECASE)
    ]
    return 2 * len(known) > len(cells)


def _cell_under(row: _Row, left: float, right: float) -> tuple[int, int] | None:
    """The cell that starts closest to where the label starts."""
    cells = [(abs(row.span(a, b)[0] - left), a, b) for a, b, _ in row.cells()]
    gap, start, end = min(cells, default=(math.inf, 0, 0))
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
        paid = parse.amount(rent.text)
        if nights is not None and nights < 0 and per_day and paid and paid % per_day == 0:
            stay = int(paid / per_day)  # impossible dates: only the rent can tell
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
        places = tuple(spans[w] for w in row_words)
        rows.append(_Row(tuple(row_words), tuple(starts), text, places, group[0][0], near / 0.45))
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
    rows = _join_halves(rows)
    start = next((i + 1 for i, r in enumerate(rows) if _is_header(r)), None)
    kept: list[tuple[_Row, tuple[int, int], list[tuple[int, int]]]] = []
    subtotals: list[Found] = []
    total = None
    adjustments: list[Found] = []
    for number, row in enumerate(rows[start or 0 :], start or 0):
        item = _item_cell(row)
        numbers = [
            (a, b) for a, b, text in row.cells() if _AMOUNT.fullmatch(parse.close_up(text.strip()))
        ]
        numbers = [cell for cell in numbers if item is None or cell[0] > item[0]]
        # Its heading may be in unknown words, but known items with amounts also show a table.
        inside = start is not None or any(_known_item(r.text[slice(*i)]) for r, i, _ in kept)
        # The first charge is just above another one. `Room : ICU` is a detail, not a charge.
        first = ":" not in row.text and _items_follow(rows[number + 1 : number + 2])
        if item is None:
            if numbers and (inside or first):
                kept.append((row, (0, 0), numbers))  # an amount whose name was not read
            continue
        label = " ".join(re.findall(r"[a-z]+", row.text[slice(*item)].lower()))
        amount = row.find(*numbers[-1]) if numbers else None
        known = _known_item(row.text[slice(*item)])
        if _SUBTOTAL.fullmatch(label) or (
            not subtotals and _is_sum(row.text[slice(*item)], amount, kept)
        ):
            subtotals += [amount] if amount else []
        elif _ADJUSTMENT.fullmatch(label):
            if not amount or parse.amount(amount.text) != 0:
                adjustments.append(amount or Found(text=""))
        elif _TOTAL.fullmatch(label):
            total = amount
            break
        elif subtotals and not known:
            # Money received, or a total in unknown words. One that differs may be an altered total.
            if amount and parse.amount(amount.text) not in (0, parse.amount(subtotals[0].text)):
                subtotals.append(amount)
        elif not known and amount and "total" in label and not _items_follow(rows[number + 1 :]):
            total = amount
            break
        elif known and (kept or first):
            kept.append((row, item, numbers))  # even if its amount was not read: it must be missed
        elif start is not None or (numbers and (inside or not _LABEL.search(row.text))):
            kept.append((row, item, numbers))
    else:
        # Without a total there is no end to the table, so rows without an amount are not lines.
        kept = [line for line in kept if line[2] or _known_item(line[0].text[slice(*line[1])])]
    if adjustments or total is None:
        # After a discount or tax only the figure before it can equal the sum of the lines.
        same = len({parse.amount(found.text) for found in subtotals}) == 1
        total = subtotals[0] if same else None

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


def _known_item(name: str) -> bool:
    return item_category(parse.item(name) or "") is not Category.UNKNOWN


def _items_follow(rows: list[_Row]) -> bool:
    cells = [(row, cell) for row in rows if (cell := _item_cell(row))]
    return any(_known_item(row.text[slice(*cell)]) for row, cell in cells)


def _join_halves(rows: list[_Row]) -> list[_Row]:
    """Puts a name and its amount together when one is printed a little lower than the other."""

    def half(row: _Row) -> str:
        cells = [parse.close_up(text.strip()) for _, _, text in row.cells()]
        if all(_AMOUNT.fullmatch(text) for text in cells):
            return "amount"
        return "name" if len(cells) == 1 and _item_cell(row) else ""

    def header(row: _Row) -> bool:
        return not re.search(r"\d", row.text) and "\t" not in row.text

    joined: list[_Row] = []
    for row in rows:
        last = joined[-1] if joined else None
        if last and row.y - last.y < 0.8 * row.size:
            halves = {half(last): last, half(row): row}
            if halves.keys() == {"name", "amount"}:
                joined[-1] = _beside(halves["name"], halves["amount"])
                continue
            if header(last) and header(row):
                left, right = sorted((last, row), key=lambda r: r.spans[0][0])
                if _is_header(both := _beside(left, right)):
                    joined[-1] = both
                    continue
        joined.append(row)
    return joined


def _beside(left: _Row, right: _Row) -> _Row:
    shift = len(left.text) + 1
    return _Row(
        left.words + right.words,
        left.starts + tuple(at + shift for at in right.starts),
        f"{left.text}\t{right.text}",
        left.spans + right.spans,
        left.y,
        left.size,
    )


def _is_sum(
    name: str,
    amount: Found | None,
    above: list[tuple[_Row, tuple[int, int], list[tuple[int, int]]]],
) -> bool:
    """A total in words we do not know: no known item, and exactly the sum of the lines above."""
    if amount is None or len(above) < 2 or not all(numbers for _, _, numbers in above):
        return False
    if _known_item(name):
        return False
    amounts = [parse.amount(row.find(*numbers[-1]).text) for row, _, numbers in above]
    return parse.amount(amount.text) == sum((a for a in amounts if a), Decimal(0))


def _item_cell(row: _Row) -> tuple[int, int] | None:
    """The first cell with a known item, or else with a word, without row numbers and dates."""
    found: list[tuple[int, int]] = []
    for start, end, text in row.cells():
        if m := _NUMBERING.match(text):
            start += m.end()
        rest = row.text[start:end]
        if re.search(r"[^\W\d_]{2}", rest) and not re.fullmatch(
            rf"{parse.DATE}|\w*\d{{3,}}\w*|{_AMOUNT.pattern}", parse.close_up(rest), re.IGNORECASE
        ):
            found.append((start, end))
    return next((c for c in found if _known_item(row.text[slice(*c)])), found[0] if found else None)


def _is_header(row: _Row) -> bool:
    if re.search(r"\d", row.text):
        return False
    if re.match(r"(?i)particulars|description", row.text):
        return True
    item, amounts = _ITEM_HEAD.search(row.text), list(_AMOUNT_HEAD.finditer(row.text))
    return bool(item and amounts and "\t" in row.text[item.end() - 1 : amounts[-1].start() + 1])
