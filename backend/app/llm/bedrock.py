"""The only place that calls a hosted model: the Bedrock Converse API, through an India profile."""

import json
from decimal import Decimal
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.llm.base import LabelledImage, Llm, LlmError, Reply, ResidencyError
from app.settings import INDIA_REGIONS, Settings

MAX_TOKENS = 16_000
# The first call with a new schema can take about 90 seconds while the service prepares it.
CONFIG = Config(
    connect_timeout=5, read_timeout=120, retries={"mode": "standard", "total_max_attempts": 2}
)


def create_llm(settings: Settings) -> Llm | None:
    """None when the LLM is switched off. Refuses any model that could leave India."""
    if settings.llm_provider == "none":
        return None
    if not settings.llm_model:
        raise ValueError("LLM_MODEL is empty. Set it, or set LLM_PROVIDER=none")
    region = settings.aws_region
    check_residency(boto3.client("bedrock", region_name=region, config=CONFIG), settings.llm_model)
    client = boto3.client("bedrock-runtime", region_name=region, config=CONFIG)
    return BedrockLlm(client, settings)


def check_residency(control: Any, model_id: str) -> None:
    """The profile's name is not proof, so ask where it can send requests."""
    if not model_id.startswith("in."):
        raise ResidencyError(f"{model_id} is not an India profile")
    try:
        profile = control.get_inference_profile(inferenceProfileIdentifier=model_id)
    except (BotoCoreError, ClientError) as exc:
        raise ResidencyError(f"could not check where {model_id} runs: {_reason(exc)}") from exc
    # arn:aws:bedrock:<region>::foundation-model/<name>; the region is empty for global routing.
    regions = {model["modelArn"].split(":")[3] for model in profile["models"]}
    if not regions or not regions <= set(INDIA_REGIONS):
        outside = sorted(r or "anywhere" for r in regions - set(INDIA_REGIONS))
        raise ResidencyError(f"{model_id} can run outside India: {outside}")


class BedrockLlm:
    def __init__(self, client: Any, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    def ask(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        images: tuple[LabelledImage, ...] = (),
    ) -> Reply:
        content: list[dict[str, Any]] = []
        for image in images:
            content.append({"text": f"Page {image.label}:"})
            content.append({"image": {"format": "jpeg", "source": {"bytes": image.jpeg}}})
        content.append({"text": prompt})
        json_schema = {"name": "answer", "schema": json.dumps(schema)}
        output: dict[str, Any] = {
            "textFormat": {"type": "json_schema", "structure": {"jsonSchema": json_schema}}
        }
        if self._settings.llm_effort:
            output["effort"] = self._settings.llm_effort
        try:
            response = self._client.converse(
                modelId=self._settings.llm_model,
                system=[{"text": system}],
                messages=[{"role": "user", "content": content}],
                inferenceConfig={"maxTokens": MAX_TOKENS},
                outputConfig=output,
            )
        except (BotoCoreError, ClientError) as exc:
            raise LlmError(_reason(exc)) from exc
        return self._reply(response)

    def _reply(self, response: dict[str, Any]) -> Reply:
        if response["stopReason"] != "end_turn":
            raise LlmError(f"stopped early: {response['stopReason']}")
        blocks = response["output"]["message"]["content"]
        try:
            data = json.loads("".join(block.get("text", "") for block in blocks))
        except json.JSONDecodeError as exc:
            raise LlmError("the answer is not JSON") from exc
        if not isinstance(data, dict):
            raise LlmError("the answer is not a JSON object")
        usage = response["usage"]
        return Reply(
            data=data,
            model_id=self._settings.llm_model,
            input_tokens=usage["inputTokens"],
            output_tokens=usage["outputTokens"],
            latency_ms=response["metrics"]["latencyMs"],
            cost_inr=self._cost(usage["inputTokens"], usage["outputTokens"]),
        )

    def _cost(self, input_tokens: int, output_tokens: int) -> Decimal | None:
        s = self._settings
        if s.llm_usd_per_m_input is None or s.llm_usd_per_m_output is None or s.usd_inr is None:
            return None
        usd = input_tokens * s.llm_usd_per_m_input + output_tokens * s.llm_usd_per_m_output
        return (usd / 1_000_000 * s.usd_inr).quantize(Decimal("0.0001"))


def _reason(exc: Exception) -> str:
    """The error code only: messages can repeat parts of the request."""
    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code", "unknown error"))
    return type(exc).__name__
