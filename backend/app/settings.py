"""All configuration, read from the environment. See .env.example."""

from decimal import Decimal
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings

INDIA_REGIONS = ("ap-south-1", "ap-south-2")
PLACEHOLDER_SECRET = "change-me"  # noqa: S105


class Settings(BaseSettings):
    app_env: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+psycopg://claims:claims@db:5432/claims"
    storage_dir: str = "/data/files"
    public_base_url: str = "http://localhost:8080"
    session_secret: str = PLACEHOLDER_SECRET
    seed_pack: bool = True
    worker_threads: int = Field(default=4, ge=1, le=16)

    eval_hook_enabled: bool = False
    eval_auto_submit_to_core: bool = False

    core_base_url: str = ""
    core_username: str = ""
    core_password: str = ""
    core_submit_enabled: bool = True
    """Off: officers' decisions stay here. Members are still looked up."""

    llm_provider: Literal["sarvam", "bedrock", "none"] = "none"
    sarvam_api_key: SecretStr = SecretStr("")
    aws_region: str = "ap-south-1"
    llm_model: str = ""
    llm_effort: Literal["", "low", "medium", "high"] = "low"
    """Bedrock only: how much the model thinks before it copies. Empty leaves it to the model."""
    llm_inr_per_m_input: Decimal | None = None
    llm_inr_per_m_output: Decimal | None = None
    llm_usd_per_m_input: Decimal | None = None
    llm_usd_per_m_output: Decimal | None = None
    usd_inr: Decimal | None = None

    @model_validator(mode="after")
    def _check_residency_and_secrets(self) -> Self:
        if self.llm_provider == "bedrock":
            if self.aws_region not in INDIA_REGIONS:
                raise ValueError(f"AWS_REGION must be one of {INDIA_REGIONS}")
            if self.llm_model and not self.llm_model.startswith("in."):
                raise ValueError("LLM_MODEL must be an India profile (starts with 'in.')")
        if self.app_env == "production" and self.session_secret in ("", PLACEHOLDER_SECRET):
            raise ValueError("SESSION_SECRET must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
