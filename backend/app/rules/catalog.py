"""Printed names to categories, by a fixed list of names and a fixed list of words."""

import re
from enum import StrEnum
from functools import lru_cache

from app.domain.models import Category, Condition
from app.rules.ruleset import load_yaml


def _key(name: str) -> str:
    """Ignores case, punctuation, spaces and "&": OCR often joins words, and reads GI as Gl."""
    plain = "".join(re.findall(r"[a-z0-9]+", name.lower().replace("&", "and")))
    return plain.replace("l", "i").replace("1", "i")


def _index[E: StrEnum](section: str, enum: type[E]) -> dict[str, E]:
    index: dict[str, E] = {}
    for value, names in load_yaml("catalog.yaml")[section].items():
        for name in names:
            if index.setdefault(_key(name), enum(value)) is not enum(value):
                raise ValueError(f"{name!r} is listed under two entries")
    return index


@lru_cache
def _items() -> dict[str, Category]:
    return _index("items", Category)


@lru_cache
def _conditions() -> dict[str, Condition]:
    return _index("conditions", Condition)


@lru_cache
def _words() -> tuple[re.Pattern[str], dict[str, str]]:
    groups = {
        _key(word): group
        for group, words in load_yaml("catalog.yaml")["words"].items()
        for word in words
    }
    longest_first = "|".join(sorted(groups, key=len, reverse=True))
    return re.compile(longest_first), groups


REDUCED_WITH_THE_ROOM = {
    Category.NURSING,
    Category.DOCTOR_VISIT,
    Category.SURGEON,
    Category.ANAESTHETIST,
    Category.OT,
}
PAID_IN_FULL = {
    Category.PHARMACY,
    Category.IMPLANTS,
    Category.CONSUMABLES,
    Category.DIAGNOSTICS,
}


@lru_cache(maxsize=1000)
def item_category(name: str) -> Category:
    """`unknown` unless the whole name is understood: it decides how much is paid."""
    if listed := _items().get(_key(name)):
        return listed
    pattern, groups = _words()
    found: list[Category] = []
    for part in name.split():
        word = _key(part.removesuffix("'s").replace("'s", ""))
        if not re.fullmatch(f"(?:{pattern.pattern})*", word):
            return Category.UNKNOWN
        found += [Category(g) for w in pattern.findall(word) if (g := groups[w]) != "ignored"]
    kinds = set(found)
    alike = len(kinds) == 1 or kinds <= REDUCED_WITH_THE_ROOM or kinds <= PAID_IN_FULL
    return found[0] if kinds and alike else Category.UNKNOWN


def condition(diagnosis: str) -> Condition:
    """`Cataract - day care surgery` is a cataract."""
    name = _key(diagnosis)
    plain = re.sub(r"daycare(?:procedure|surgery|treatment)?", "", name)
    return _conditions().get(name) or _conditions().get(plain, Condition.UNKNOWN)


@lru_cache
def _spellings() -> dict[str, str]:
    data = load_yaml("catalog.yaml")
    return {
        _key(name): name
        for section in ("items", "conditions")
        for names in data[section].values()
        for name in names
    }


def known_spelling(name: str) -> str | None:
    """Puts back lost spaces in a known name, and its usual form if the letters are odd."""
    known = _spellings().get(_key(name))
    if known is None:
        return None
    odd = name.isupper() or re.search(r"[a-z][A-Z]|\b[a-z]\w*[A-Z]", name)
    misread = name.casefold() != known.casefold() and len(name) == len(known)
    return known if len(known.split()) > len(name.split()) or odd or misread else None
