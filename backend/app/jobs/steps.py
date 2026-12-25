"""The pipeline's steps by name."""

from sqlalchemy import Engine

from app.core_adapter.client import get_client
from app.core_adapter.reconcile import core_steps
from app.jobs.pipeline import Pipeline
from app.jobs.runner import Step
from app.llm.create import create_llm
from app.settings import get_settings
from app.storage import Storage


def build_steps(engine: Engine) -> dict[str, Step]:
    """Fails at startup if the LLM is set up wrongly. Without CORE_BASE_URL no policy can be
    checked, and decisions for the core stay queued."""
    settings, client = get_settings(), get_client()
    pipeline = Pipeline(
        engine=engine,
        storage=Storage(settings.storage_dir),
        llm=create_llm(settings),
        core=client,
        allow_private_downloads=settings.app_env == "test",
    )
    return pipeline.steps() | (core_steps(engine, client) if client else {})
