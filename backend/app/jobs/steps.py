"""The pipeline's steps by name. T06 adds the claim-processing ones."""

from sqlalchemy import Engine

from app.core_adapter.client import get_client
from app.core_adapter.reconcile import core_steps
from app.jobs.runner import Step


def build_steps(engine: Engine) -> dict[str, Step]:
    """Without CORE_BASE_URL the core's jobs stay queued."""
    client = get_client()
    return core_steps(engine, client) if client else {}
