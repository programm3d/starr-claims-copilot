"""Compares the OCR and LLM readings of a claim and settles on one value each, with evidence.

Where they differ, only a value that one of them really read can win, and only if arithmetic or
another page supports it. Otherwise the value stays, marked low, and an officer looks.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from decimal import Decimal
from itertools import product
from typing import Any

from app.db.models import Confidence, DocType
from app.domain.models import Category, Condition, Issue, LineItem, Model, Room, RoomType
from app.extraction import parse
from app.extraction.ocr import Box
from app.extraction.readings import Found, PageReading, RawLine
from app.fraud.models import BillReading, Reading, Source
from app.fraud.signals import normalize_bill_no
from app.rules.catalog import condition, item_category

HARD_TO_READ = 0.8
MAX_DIFFERENCES = 10

PARSERS: dict[str, Callable[[str], Any]] = {
    "name": parse.person,
    "age": parse.age,
    "birth_date": parse.birth_day,
    "policy_number": parse.policy_number,
    "admitted": parse.day,
    "discharged": parse.day,
    "diagnosis": parse.diagnosis,
    "procedure": parse.phrase,
    "history": parse.phrase,
    "bill_no": parse.bill_number,
    "bill_date": parse.day,
    "room": parse.rooms,
    "printed_total": parse.amount,
    "plan": parse.phrase,
    "sum_insured": parse.amount,
    "collected": parse.day,
    "hospital": parse.phrase,
    "day_care": parse.phrase,
}
"""The last two are read by OCR alone."""
OUTPUT_NAMES = {
    "name": "patient_name",
    "admitted": "admission_date",
    "discharged": "discharge_date",
}
"""Names used outside extraction. The others keep their own."""
REPEATED = ("name", "policy_number", "admitted", "discharged")
"""Printed on several pages, so another page can support one of two readings."""
AFTER_TOTAL = re.compile(
    r"(?i)\b(?:tot(?:al)?|nett?|gross|amount|amt|bal(?:ance)?|due|paid|payable|adv(?:ance)?"
    r"|received|refund)\b"
)
"""Words that show a row below the total is not a charge."""


class Value(Model):
    """One field of one page."""

    name: str
    value: Any
    text: str
    page_id: str
    box: Box | None = None
    confidence: Confidence
    method: str
    """ocr, llm, or both; `+` names what settled a difference."""


class Line(Model):
    description: str
    category: Category
    suggested: bool = False
    amount: Decimal
    page_id: str
    box: Box | None = None
    confidence: Confidence


class Bill(Model):
    page_ids: tuple[str, ...]
    bill_no: str | None
    lines: tuple[Line, ...]
    printed_total: Decimal | None
    amounts_agree: bool
    confidence: Confidence

    @property
    def line_total(self) -> Decimal:
        return sum((line.amount for line in self.lines), Decimal(0))


class Extraction(Model):
    values: tuple[Value, ...]
    bills: tuple[Bill, ...]
    readings: tuple[Reading, ...]
    bill_readings: tuple[BillReading, ...]
    lab_dates: tuple[date, ...]
    diagnosis: str | None
    condition: Condition
    rooms: tuple[Room, ...]
    eyes: int | None
    day_care: bool
    """The discharge summary has the words "day care"."""
    hospital: str | None
    """As printed, if it was read well enough to recognise it on other claims."""
    doc_types: dict[str, DocType]
    issues: tuple[Issue, ...]

    @property
    def lines(self) -> tuple[LineItem, ...]:
        return tuple(
            LineItem(
                description=line.description,
                category=line.category,
                amount=line.amount,
                room=self._room_of(line),
                suggested=line.suggested,
            )
            for bill in self.bills
            for line in bill.lines
        )

    @property
    def total_billed(self) -> Decimal | None:
        return sum((b.line_total for b in self.bills), Decimal(0)) if self.bills else None

    def _room_of(self, line: Line) -> int | None:
        """Only needed with several rooms: the one whose rate times days is this rent."""
        if len(self.rooms) < 2 or line.category is not Category.ROOM_RENT:
            return None
        fits = [
            i
            for i, r in enumerate(self.rooms)
            if r.rate and r.days and r.rate * r.days == line.amount
        ]
        if len(fits) != 1:
            wants_icu = "icu" in line.description.lower()
            fits = [
                i for i, r in enumerate(self.rooms) if (r.room_type is RoomType.ICU) == wants_icu
            ]
        return fits[0] if len(fits) == 1 else None

    def chosen(self, name: str, value: object) -> Value | None:
        """The best evidence for a value the later checks settled on."""
        ranked = sorted(
            (v for v in self.values if v.name == name and v.value == value),
            key=lambda v: list(Confidence).index(v.confidence),
        )
        return ranked[0] if ranked else None


def reconcile(
    policy_number: str,
    ocr: Sequence[PageReading],
    llm: dict[str, PageReading],
    look_again: Callable[[str], PageReading],
) -> Extraction:
    """`look_again` reads a page once more by OCR, from an image prepared differently."""
    pages = [_Page(first, llm.get(first.page_id), look_again) for first in ocr]
    known = _printed_elsewhere(pages)
    for page in pages:
        page.settle(known)
    issues: list[Issue] = []
    bill_pages = [p for p in pages if p.doc_type is DocType.BILL]
    summary = [p for p in pages if p.doc_type is DocType.DISCHARGE]
    bills = _merge_copies(bill_pages, issues)
    _complete_room(bill_pages, bills, _nights([*bill_pages, *summary]))
    values = [value for page in pages for value in page.values.values()]

    numbers = {
        v.value for v in values if v.name == "policy_number" and v.confidence is not Confidence.LOW
    }
    if numbers - {policy_number}:
        message = f"The documents show policy number {', '.join(sorted(numbers))}."
        issues.append(Issue(code="policy_number_differs", message=message))

    for bill in bills:
        if bill.confidence is Confidence.LOW:
            message = "The bill's amounts could not be read with confidence."
            issues.append(Issue(code="low_confidence_lines", message=message))
    if not any(bill.lines for bill in bills):
        issues.append(Issue(code="bill_missing", message="No readable hospital bill was found."))

    diagnosis = _best(p.values.get("diagnosis") for p in [*summary, *bill_pages])
    if diagnosis is None or diagnosis.confidence is Confidence.LOW:
        message = "The diagnosis was not found or could not be read with confidence."
        issues.append(Issue(code="diagnosis_unclear", message=message))
    room = _best(p.values.get("room") for p in bill_pages)
    if room and room.confidence is not Confidence.HIGH and not _fits_the_rent(room.value, bills):
        message = "The room type or rate could not be read with confidence."
        issues.append(Issue(code="low_confidence_room", message=message))

    stays = [*bill_pages, *summary]
    for name, what in (
        ("name", "patient's name"),
        ("admitted", "admission date"),
        ("discharged", "discharge date"),
    ):
        best = _best(p.values.get(name) for p in stays)
        if best is None or best.confidence is Confidence.LOW:
            message = f"The {what} was not found or could not be read with confidence."
            issues.append(Issue(code=f"{OUTPUT_NAMES[name]}_unclear", message=message))
        elif name == "name":
            for kind, group in (("bill", bill_pages), ("discharge summary", summary)):
                if group and not any("name" in p.values for p in group):
                    message = f"The {kind} does not show whose it is, or it could not be read."
                    issues.append(Issue(code="patient_name_unclear", message=message))

    treatment = " ".join(
        p.values[n].text for p in summary for n in ("diagnosis", "procedure") if n in p.values
    )
    hospital = _best(p.values.get("hospital") for p in bill_pages)
    if hospital and hospital.confidence is Confidence.LOW:
        hospital = None
    return Extraction(
        values=tuple(
            v.model_copy(update={"name": OUTPUT_NAMES.get(v.name, v.name)}) for v in values
        ),
        bills=bills,
        readings=tuple(r for p in pages if (r := p.reading(known))),
        bill_readings=tuple(_bill_reading(b, bill_pages) for b in bills),
        lab_dates=tuple(
            p.values["collected"].value
            for p in pages
            if "collected" in p.values and p.values["collected"].confidence is not Confidence.LOW
        ),
        diagnosis=diagnosis.value if diagnosis else None,
        condition=condition(diagnosis.value) if diagnosis else Condition.UNKNOWN,
        rooms=room.value if room else (Room(room_type=None),),
        eyes=2 if re.search(r"(?i)\bbilateral\b|both eyes", treatment) else 1,
        day_care=any("day_care" in p.values for p in summary)
        or bool(re.search(r"(?i)\bday ?-? ?care\b", treatment)),
        hospital=hospital.value if hospital else None,
        doc_types={p.page_id: p.doc_type for p in pages},
        issues=tuple(issues),
    )


class _Page:
    def __init__(
        self,
        ocr: PageReading,
        llm: PageReading | None,
        look_again: Callable[[str], PageReading],
    ) -> None:
        self.page_id = ocr.page_id
        self.ocr, self.llm = _end_at_total(ocr, llm), llm
        # Keywords decide the type; the LLM only when they do not.
        self.doc_type = ocr.doc_type or (llm.doc_type if llm else None) or DocType.OTHER
        self.values: dict[str, Value] = {}
        self.bill: Bill | None = None
        self._look_again = look_again
        self._second: PageReading | None = None

    def second_look(self) -> PageReading:
        if self._second is None:
            self._second = _end_at_total(self._look_again(self.page_id), self.llm)
        return self._second

    def parsed(self) -> Iterable[tuple[str, Any]]:
        for reader in (self.ocr, self.llm):
            for name, found in reader.fields.items() if reader else ():
                if (value := PARSERS[name](found.text)) is not None:
                    yield name, value

    def settle(self, known: dict[str, Counter[Any]]) -> None:
        if self.doc_type is DocType.OTHER:
            return
        for name in PARSERS:
            if name != "printed_total" and (value := self._settle_field(name, known)):
                self.values[name] = value
        if self.doc_type is DocType.BILL:
            self._settle_bill()

    def _settle_field(self, name: str, known: dict[str, Counter[Any]]) -> Value | None:
        a = self.ocr.fields.get(name)
        b = self.llm.fields.get(name) if self.llm else None
        x = PARSERS[name](a.text) if a else None
        y = PARSERS[name](b.text) if b else None

        def value(chosen: Found, parsed: Any, confidence: Confidence, method: str) -> Value:
            box = a.box if a and (chosen is a or _same(parsed, x)) else None
            return Value(
                name=name,
                value=parsed,
                text=chosen.text,
                page_id=self.page_id,
                box=box,
                confidence=confidence,
                method=method,
            )

        if a and b and x is not None and y is not None:
            if _same(x, y):
                # The LLM keeps spaces that OCR drops.
                return value(b, y, Confidence.HIGH, "both")
            supported = self._supported(name, x, y, known)
            if supported == "ocr":
                return value(a, x, Confidence.MEDIUM, "ocr+other page")
            # The LLM may "correct" a tampered value to one that fits. If OCR reads its own
            # value twice, the page really may say that, so an officer has to look.
            again = self.second_look().fields.get(name)
            second = PARSERS[name](again.text) if again else None
            if _same(second, x):
                return value(a, x, Confidence.LOW, "ocr")
            if supported == "llm" or _same(second, y):
                return value(b, y, Confidence.MEDIUM, "llm+support")
            return value(b, y, Confidence.LOW, "llm")
        if a and x is not None:
            sure = a.confidence >= HARD_TO_READ
            return value(a, x, Confidence.MEDIUM if sure else Confidence.LOW, "ocr")
        if b and y is not None:
            return value(b, y, Confidence.MEDIUM, "llm")
        return None

    def _supported(self, name: str, x: Any, y: Any, known: dict[str, Counter[Any]]) -> str | None:
        """Which of two readings is also printed on another page, if only one is."""
        if name not in REPEATED:
            return None
        # This page counts once for each, so more than one means another page.
        by_x, by_y = known[name][_key(x)] > 1, known[name][_key(y)] > 1
        return None if by_x == by_y else "ocr" if by_x else "llm"

    def _settle_bill(self) -> None:
        readers = [("ocr", self.ocr), *([("llm", self.llm)] if self.llm else [])]
        options = [
            _Table.of(method, reading) for method, reading in readers if reading and reading.lines
        ]
        if len(options) == 2 and options[0].same_as(options[1]):
            self._set_bill(options[1], Confidence.HIGH, agree=True, method="both")
            return
        if len(options) == 1 and not options[0].adds_up:
            # Only one reader saw the table: read it again before suspecting the bill.
            options.append(_Table.of("second look", self.second_look()))
            if options[0].same_as(options[1]):
                self._set_bill(options[0], Confidence.MEDIUM, agree=True, method=options[0].method)
                return
        settled = _the_one_that_adds_up(options)
        if settled and settled is not options[0] and options[0].method == "ocr":
            # As above: a total that adds up is no proof if OCR twice reads one that does not.
            if _Table.of("", self.second_look()).same_as(options[0]):
                settled = None
        if settled:
            self._set_bill(settled, Confidence.MEDIUM, agree=True, method=settled.method)
        elif options:
            self._set_bill(options[0], Confidence.LOW, agree=False, method=options[0].method)

    def _set_bill(
        self, table: "_Table", confidence: Confidence, *, agree: bool, method: str
    ) -> None:
        if not table.complete:
            confidence = Confidence.LOW
        boxes = {
            (parse.squash(line.description.text), parse.amount(line.amount.text)): line.amount.box
            for line in self.ocr.lines
        }
        number = self.values.get("bill_no")
        self.bill = Bill(
            page_ids=(self.page_id,),
            bill_no=number.value if number else None,
            lines=tuple(
                Line(
                    description=text,
                    category=item_category(text),
                    amount=amount,
                    page_id=self.page_id,
                    box=boxes.get((parse.squash(text), amount)),
                    confidence=confidence,
                )
                for text, amount in table.rows
                if amount is not None
            ),
            printed_total=table.total,
            amounts_agree=agree,
            confidence=confidence,
        )
        if table.total is not None:
            printed = self.ocr.fields.get("printed_total")
            seen = printed and parse.amount(printed.text) == table.total
            self.values["printed_total"] = Value(
                name="printed_total",
                value=table.total,
                text=printed.text if printed and seen else str(table.total),
                page_id=self.page_id,
                box=printed.box if printed and seen else None,
                confidence=confidence,
                method=method,
            )

    def reading(self, known: dict[str, Counter[Any]]) -> Reading | None:
        """A value that only the LLM read, on this page alone, is no ground for an accusation."""
        sources = {
            DocType.BILL: Source.BILL,
            DocType.DISCHARGE: Source.DISCHARGE,
            DocType.ID: Source.ID_CARD,
        }
        if self.doc_type not in sources:
            return None
        got = {name: v.value for name, v in self.values.items()}
        low = {
            name
            for name, v in self.values.items()
            if v.confidence is Confidence.LOW
            or (v.method == "llm" and known[name][_key(v.value)] < 2)
        }
        born = got.get("birth_date")
        return Reading(
            source=sources[self.doc_type],
            name=got.get("name"),
            age=got.get("age"),
            birth_year=born.year if born else None,
            admitted=got.get("admitted"),
            discharged=got.get("discharged"),
            doubtful=frozenset("birth_year" if name == "birth_date" else name for name in low),
        )


type _ParsedRow = tuple[str, Decimal | None]


class _Table:
    """One reading of a bill's table."""

    def __init__(self, method: str, rows: Sequence[_ParsedRow], total: Decimal | None) -> None:
        self.method, self.rows, self.total = method, rows, total

    @classmethod
    def of(cls, method: str, reading: PageReading) -> "_Table":
        total = reading.fields.get("printed_total")
        rows = [_row(line) for line in reading.lines]
        return cls(method, rows, parse.amount(total.text) if total else None)

    @property
    def complete(self) -> bool:
        return all(text and amount is not None for text, amount in self.rows)

    @property
    def adds_up(self) -> bool:
        amounts = [amount for _, amount in self.rows if amount is not None]
        return self.complete and sum(amounts, Decimal(0)) == self.total

    def same_as(self, other: "_Table") -> bool:
        return (
            self.total == other.total
            and len(self.rows) == len(other.rows)
            and all(_same_row(a, b) for a, b in zip(self.rows, other.rows, strict=True))
        )


def _row(line: RawLine) -> tuple[str, Decimal | None]:
    return parse.item(line.description.text) or "", parse.amount(line.amount.text)


def _same_row(a: tuple[str, Decimal | None], b: tuple[str, Decimal | None]) -> bool:
    known = item_category(a[0]) is not Category.UNKNOWN
    same_item = _same(a[0], b[0]) or (known and item_category(a[0]) is item_category(b[0]))
    return same_item and a[1] == b[1]


def _the_one_that_adds_up(options: list[_Table]) -> _Table | None:
    """The only mix of values, each really read by someone, whose lines give the printed total."""
    whole = [t for t in options if t.adds_up]
    if len(whole) > 1:
        return None
    only = whole[0] if whole else None
    if len(options) != 2 or len(options[0].rows) != len(options[1].rows):
        return only
    pairs = list(zip(options[0].rows, options[1].rows, strict=True))
    if sum(a[1] != b[1] for a, b in pairs) > MAX_DIFFERENCES:
        return only
    if not all(_same_row((a[0], None), (b[0], None)) for a, b in pairs):
        return only
    totals = {t.total for t in options if t.total is not None}
    choices = [sorted({x for x in (a[1], b[1]) if x is not None}) for a, b in pairs]
    fits = [
        (amounts, total)
        for total in totals
        for amounts in product(*choices)
        if sum(amounts, Decimal(0)) == total
    ]
    if len(fits) != 1:
        return None  # two swapped amounts keep the sum, so adding up is no proof here
    if only:
        return only
    rows = [(b[0], amount) for (_, b), amount in zip(pairs, fits[0][0], strict=True)]
    return _Table("sum", rows, fits[0][1])


def _end_at_total(ocr: PageReading, llm: PageReading | None) -> PageReading:
    """OCR lists a total with unknown wording, such as `Nett Amt`, as one more charge.

    It is the total if it comes right after the lines that the LLM read, holds the figure that
    the LLM read as the total, and only rows such as a balance follow. The total itself is what
    OCR read, so one that does not fit the lines still shows. If a discount or tax was read, that
    may be why it does not fit, so an officer looks.
    """
    printed = llm.fields.get("printed_total") if llm else None
    total = parse.amount(printed.text) if printed else None
    count = len(llm.lines) if llm else 0
    if not llm or total is None or not count or len(ocr.lines) < count:
        return ocr
    own = ocr.fields.get("printed_total")
    if own and parse.amount(own.text) != total:
        return ocr
    rows = [_row(line) for line in ocr.lines]
    theirs = [_row(line) for line in llm.lines]
    if not all(
        _same_row((a, None), (b, None)) for (a, _), (b, _) in zip(rows, theirs, strict=False)
    ):
        return ocr
    fits = sum((amount or Decimal(0) for _, amount in rows[:count]), Decimal(0)) == total
    after = rows[count:]
    if not after:
        # `Total Due` can be a balance. It is the total if it also equals the sum of the lines.
        due = next((a for a in ocr.adjustments if parse.amount(a.text) == total), None)
        if own or not due or not fits:
            return ocr
        return ocr.model_copy(update={"fields": ocr.fields | {"printed_total": due}})
    if ocr.adjustments and not fits:
        return ocr
    if after[0][1] != total or any(
        amount is None or amount > total or item_category(text) is not Category.UNKNOWN
        for text, amount in after
    ):
        return ocr
    if not all(AFTER_TOTAL.search(text) for text, _ in after[1:]):
        return ocr
    fields = ocr.fields | {"printed_total": own or ocr.lines[count].amount}
    return ocr.model_copy(update={"lines": ocr.lines[:count], "fields": fields})


def _nights(pages: list[_Page]) -> int | None:
    ends = [_best(p.values.get(name) for p in pages) for name in ("admitted", "discharged")]
    if any(end is None or end.confidence is Confidence.LOW for end in ends):
        return None
    admitted, discharged = (end.value for end in ends if end)
    return int((discharged - admitted).days)


def _complete_room(pages: list[_Page], bills: tuple[Bill, ...], nights: int | None) -> None:
    """Puts together a room type, rate and days that are printed apart.

    Only if the printed rate times the days, as printed or from the dates, is the printed rent.
    """
    if any("room" in p.values for p in pages) or len(bills) != 1:
        return
    rents = [line for line in bills[0].lines if line.category is Category.ROOM_RENT]
    if bills[0].confidence is Confidence.LOW or len(rents) != 1:
        return
    for page in pages:
        printed_rate, printed_days = page.ocr.room_rate, page.ocr.room_days
        rate = parse.leading_amount(printed_rate.text) if printed_rate else None
        days = parse.days(printed_days.text) if printed_days else nights
        if not printed_rate or not rate or not days or rate * days != rents[0].amount:
            continue
        found = [r.fields["room"] for r in (page.ocr, page.llm) if r and "room" in r.fields]
        types = {kind for f in found if (kind := parse.room_type(f.text))}
        room = Room(room_type=types.pop() if len(types) == 1 else None, rate=rate, days=days)
        name = found[0].text.split("@")[0].strip() if found else "Room"
        page.values["room"] = Value(
            name="room",
            value=(room,),
            text=f"{name} @ {rate}/day x {days}",
            page_id=page.page_id,
            box=printed_rate.box,
            confidence=Confidence.MEDIUM,
            method="ocr+rent",
        )
        return


def _merge_copies(pages: list[_Page], issues: list[Issue]) -> tuple[Bill, ...]:
    """The same bill scanned twice is one bill. Different bills all count."""
    bills: list[Bill] = []
    for bill in (p.bill for p in pages if p.bill):
        twin = next((b for b in bills if _same_bill(b, bill)), None)
        if twin is None:
            bills.append(bill)
            continue
        better, other = (bill, twin) if _rank(bill) < _rank(twin) else (twin, bill)
        merged = {"page_ids": twin.page_ids + bill.page_ids}
        if _money(better) != _money(other) and _rank(other) < 2:
            message = "Two copies of the same bill show different amounts."
            issues.append(Issue(code="bill_copies_differ", message=message))
        bills[bills.index(twin)] = better.model_copy(update=merged)
    if len(bills) > 1:
        message = f"The claim has {len(bills)} different bills. Their lines were added up."
        issues.append(Issue(code="several_bills", message=message))
    return tuple(bills)


def _same_bill(a: Bill, b: Bill) -> bool:
    if a.bill_no and b.bill_no:
        return normalize_bill_no(a.bill_no) == normalize_bill_no(b.bill_no)
    return _money(a) == _money(b)


def _money(bill: Bill) -> tuple[Any, ...]:
    return bill.printed_total, [line.amount for line in bill.lines]


def _rank(item: Bill | Value) -> int:
    return list(Confidence).index(item.confidence)


def _bill_reading(bill: Bill, pages: list[_Page]) -> BillReading:
    values = [p.values for p in pages if p.page_id in bill.page_ids]
    dated = _best(v.get("bill_date") for v in values)
    room = _best(v.get("room") for v in values)
    days = [r.days for r in room.value] if room else []
    return BillReading(
        bill_no=bill.bill_no,
        line_total=bill.line_total,
        printed_total=bill.printed_total,
        amounts_agree=bill.amounts_agree and bill.confidence is not Confidence.LOW,
        bill_date=dated.value if dated else None,
        room_days=sum(days) if days and all(days) else None,
    )


def _fits_the_rent(rooms: tuple[Room, ...], bills: tuple[Bill, ...]) -> bool:
    lines = [line for bill in bills for line in bill.lines if line.category is Category.ROOM_RENT]
    rent = sum((line.amount for line in lines), Decimal(0))
    return rent > 0 and rent == sum((r.rate or 0) * (r.days or 0) for r in rooms)


def _best(values: Iterable[Value | None]) -> Value | None:
    return min((v for v in values if v), key=_rank, default=None)


def _printed_elsewhere(pages: list[_Page]) -> dict[str, Counter[Any]]:
    """On how many pages each value was read. Handwriting supports nothing."""
    seen: dict[str, Counter[Any]] = {name: Counter() for name in PARSERS}
    for page in pages:
        if page.doc_type is not DocType.PRESCRIPTION:
            for name, value in {(n, _key(v)) for n, v in page.parsed()}:
                seen[name][value] += 1
    return seen


def _key(value: Any) -> Any:
    return parse.squash(value) if isinstance(value, str) else value


def _same(a: Any, b: Any) -> bool:
    return a is not None and bool(_key(a) == _key(b))
