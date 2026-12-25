"""Typed view of the rules files. A typo in a file fails at load, not on a claim.

Each version of the rules is a whole file. A claim gets the version for its admission date.
"""

from datetime import date
from decimal import Decimal
from functools import lru_cache
from importlib.resources import files
from typing import Any, Self

import yaml
from pydantic import Field, model_validator

from app.domain.models import Category, ClaimType, Condition, Model, RoomType

VERSIONS = ("rules-2026.1.yaml", "rules-2027.1.yaml")
"""Oldest first."""


def load_yaml(name: str) -> Any:
    return yaml.safe_load(files("app.rules").joinpath("data", name).read_text("utf-8"))


class WaitingPeriod(Model):
    clause: str
    months: int = 0
    days: int = 0
    only: frozenset[Condition] | None = None
    exempt: frozenset[Condition] = Field(default=frozenset(), alias="except")

    def covers(self, condition: Condition) -> bool:
        return condition not in self.exempt and (self.only is None or condition in self.only)


class Exclusions(Model):
    clause: str
    conditions: frozenset[Condition]


class RoomRent(Model):
    clauses: tuple[str, ...]
    claim_types: frozenset[ClaimType]
    """Types whose room rent is limited. The others have no room stay."""
    reduced_with_room: frozenset[Category]


class Limit(Model):
    amount: Decimal | None = None
    percent: Decimal | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.amount is None) == (self.percent is None):
            raise ValueError("give either amount or percent")
        return self

    def per_day(self, sum_insured: Decimal) -> Decimal:
        if self.amount is not None:
            return self.amount
        assert self.percent is not None  # noqa: S101
        return sum_insured * self.percent / 100


class SubLimit(Model):
    clause: str
    condition: Condition
    per_eye: Decimal


class Copay(Model):
    clause: str
    percent: Decimal = Field(gt=0, le=100)
    min_age: int | None = None
    network: bool | None = None
    why: str = ""
    """For the reason, such as `under this plan`."""


class Plan(Model):
    wording: str
    core_code: str
    """The plan name used by the core system."""
    room_limits: dict[RoomType, Limit]
    sub_limits: tuple[SubLimit, ...]
    copay: tuple[Copay, ...]

    @model_validator(mode="after")
    def _all_room_types(self) -> Self:
        if set(self.room_limits) != set(RoomType):
            raise ValueError("every room type needs a limit")
        return self


class Ruleset(Model):
    ruleset_version: str
    effective_from: date | None
    """The first admission date it applies to. None for the oldest."""
    approve_ratio: Decimal
    claim_types: frozenset[ClaimType]
    waiting_periods: tuple[WaitingPeriod, ...]
    minimum_stay_clause: str
    exclusions: Exclusions
    non_payable_clause: str
    sum_insured_clause: str
    room_rent: RoomRent
    max_copay_percent: Decimal = Decimal(100)
    plans: dict[str, Plan]

    def plan_for_core_code(self, code: str) -> str:
        """KeyError if the core returns a plan we have no rules for."""
        return {plan.core_code: name for name, plan in self.plans.items()}[code]


@lru_cache
def rulesets() -> tuple[Ruleset, ...]:
    return tuple(Ruleset.model_validate(load_yaml(name)) for name in VERSIONS)


def ruleset_for(admitted: date) -> Ruleset:
    return next(
        r for r in reversed(rulesets()) if r.effective_from is None or r.effective_from <= admitted
    )


def latest_ruleset() -> Ruleset:
    """For what every version has in common: the names of the plans and their wordings."""
    return rulesets()[-1]
