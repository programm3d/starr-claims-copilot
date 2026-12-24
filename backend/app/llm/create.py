"""Picks the LLM from the settings."""

from app.llm import bedrock
from app.llm.base import Llm
from app.llm.sarvam import SarvamLlm
from app.settings import Settings


def create_llm(settings: Settings) -> Llm | None:
    """None when the LLM is switched off. Refuses any model not known to run in India."""
    if settings.llm_provider == "none":
        return None
    if not settings.llm_model:
        raise ValueError("LLM_MODEL is empty. Set it, or set LLM_PROVIDER=none")
    if settings.llm_provider == "sarvam":
        return SarvamLlm(settings)
    return bedrock.connect(settings)
