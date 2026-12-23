"""Policy clause text, for citations. Built from the policy PDFs by tools/build_clauses.py."""

from functools import lru_cache

from app.domain.models import Model
from app.rules.ruleset import current_ruleset, load_yaml


class Clause(Model):
    page: int
    text: str


@lru_cache
def _clauses() -> dict[str, dict[str, Clause]]:
    return {
        wording: {number: Clause.model_validate(clause) for number, clause in clauses.items()}
        for wording, clauses in load_yaml("clauses.yaml").items()
    }


def clause(plan: str, number: str) -> Clause:
    """The clause as worded in this plan's policy. KeyError if it does not exist."""
    return _clauses()[current_ruleset().plans[plan].wording][number]
