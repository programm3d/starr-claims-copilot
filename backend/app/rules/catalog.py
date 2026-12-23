"""Printed names to categories, by exact match on a fixed list."""

import re
from enum import StrEnum
from functools import lru_cache

from app.domain.models import Category, Condition
from app.rules.ruleset import load_yaml


def _key(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", name.lower().replace(".", "")))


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
    return _conditions().get(_key(diagnosis), Condition.UNKNOWN)
