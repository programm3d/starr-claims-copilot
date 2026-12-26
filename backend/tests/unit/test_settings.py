import pytest
from pydantic import ValidationError

from app.settings import Settings


def test_defaults_are_safe() -> None:
    settings = Settings()
    assert settings.eval_hook_enabled is False
    assert settings.eval_auto_submit_to_core is False
    assert settings.core_submit_enabled is True


@pytest.mark.parametrize("model", ["global.vendor.model", "us.vendor.model", "vendor.model"])
def test_model_outside_india_is_refused(model: str) -> None:
    with pytest.raises(ValidationError, match="India profile"):
        Settings(llm_provider="bedrock", llm_model=model)


def test_region_outside_india_is_refused() -> None:
    with pytest.raises(ValidationError, match="AWS_REGION"):
        Settings(llm_provider="bedrock", llm_model="in.vendor.model", aws_region="us-east-1")


def test_india_profile_is_accepted() -> None:
    assert Settings(llm_provider="bedrock", llm_model="in.vendor.model").llm_model


def test_production_needs_a_real_secret() -> None:
    with pytest.raises(ValidationError, match="SESSION_SECRET"):
        Settings(app_env="production")
    assert Settings(app_env="production", session_secret="a-real-secret")
