"""Printed names to categories, by exact match on a fixed list."""

import re
from enum import StrEnum
from functools import lru_cache

from app.domain.models import Category, Condition
from app.rules.ruleset import load_yaml


def _key(name: str) -> str:
    """Ignores case, punctuation and spaces: OCR often joins words."""
    return "".join(re.findall(r"[a-z0-9]+", name.lower()))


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


def item_category(name: str) -> Category:
    return _items().get(_key(name), Category.UNKNOWN)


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
    """Puts back lost spaces in a known name, and its usual form if printed in capitals."""
    known = _spellings().get(_key(name))
    return known if known and (len(known.split()) > len(name.split()) or name.isupper()) else None
