"""Against the SDK's own definition of the service. No network and no AWS account."""

import json
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber

from app.extraction.vision import schema
from app.llm import bedrock
from app.llm.base import LabelledImage, LlmError, ResidencyError
from app.llm.create import create_llm
from app.settings import Settings

MODEL = "in.example.model-1"


def client(service: str) -> Any:
    return boto3.client(
        service,
        region_name="ap-south-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


@pytest.fixture
def control() -> Iterator[Stubber]:
    with Stubber(client("bedrock")) as stub:
        yield stub


def profile(*regions: str) -> dict[str, Any]:
    return {
        "inferenceProfileName": "x",
        "inferenceProfileArn": f"arn:aws:bedrock:ap-south-1:123456789012:inference-profile/{MODEL}",
        "inferenceProfileId": MODEL,
        "status": "ACTIVE",
        "type": "SYSTEM_DEFINED",
        "models": [{"modelArn": f"arn:aws:bedrock:{r}::foundation-model/x"} for r in regions],
    }


def test_india_profile_is_accepted(control: Stubber) -> None:
    control.add_response(
        "get_inference_profile",
        profile("ap-south-1", "ap-south-2"),
        {"inferenceProfileIdentifier": MODEL},
    )
    bedrock.check_residency(control.client, MODEL)
    control.assert_no_pending_responses()


@pytest.mark.parametrize("regions", [("ap-south-1", "us-east-1"), ("",), ("ap-south-1", "")])
def test_a_profile_that_can_leave_india_is_refused(
    control: Stubber, regions: tuple[str, ...]
) -> None:
    control.add_response("get_inference_profile", profile(*regions))
    with pytest.raises(ResidencyError, match="outside India"):
        bedrock.check_residency(control.client, MODEL)


@pytest.mark.parametrize("model", ["global.example.model-1", "us.example.model-1", "example.m"])
def test_other_profiles_are_refused_without_asking(control: Stubber, model: str) -> None:
    with pytest.raises(ResidencyError, match="not an India profile"):
        bedrock.check_residency(control.client, model)


def test_refused_when_it_cannot_be_checked(control: Stubber) -> None:
    control.add_client_error("get_inference_profile", "AccessDeniedException")
    with pytest.raises(ResidencyError, match="AccessDeniedException"):
        bedrock.check_residency(control.client, MODEL)


def test_switched_off_or_incomplete() -> None:
    assert create_llm(Settings(llm_provider="none")) is None
    with pytest.raises(ValueError, match="LLM_MODEL"):
        create_llm(Settings(llm_provider="bedrock"))


# The call itself


def answer(text: str = '{"pages": []}', stop: str = "end_turn") -> dict[str, Any]:
    thinking = {"reasoningContent": {"reasoningText": {"text": "hm"}}}
    return {
        "output": {"message": {"role": "assistant", "content": [thinking, {"text": text}]}},
        "stopReason": stop,
        "usage": {"inputTokens": 20000, "outputTokens": 1000, "totalTokens": 21000},
        "metrics": {"latencyMs": 4200},
    }


def ask(stub: Stubber, **settings: Any) -> Any:
    llm = bedrock.BedrockLlm(stub.client, Settings(llm_model=MODEL, **settings))
    with stub:
        return llm.ask(
            system="Copy.",
            prompt="Go.",
            schema=schema(),
            images=(LabelledImage("P1", b"jpeg"),),
        )


def test_request_and_reply() -> None:
    stub = Stubber(client("bedrock-runtime"))
    json_schema = {"name": "answer", "schema": json.dumps(schema())}
    expected = {
        "modelId": MODEL,
        "system": [{"text": "Copy."}],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"text": "Page P1:"},
                    {"image": {"format": "jpeg", "source": {"bytes": b"jpeg"}}},
                    {"text": "Go."},
                ],
            }
        ],
        "inferenceConfig": {"maxTokens": ANY},
        "outputConfig": {
            "textFormat": {"type": "json_schema", "structure": {"jsonSchema": json_schema}},
            "effort": "low",
        },
    }
    stub.add_response("converse", answer(), expected)
    reply = ask(
        stub,
        llm_usd_per_m_input=Decimal(3),
        llm_usd_per_m_output=Decimal(15),
        usd_inr=Decimal(90),
    )
    assert reply.data == {"pages": []}
    assert (reply.input_tokens, reply.output_tokens, reply.latency_ms) == (20000, 1000, 4200)
    assert reply.cost_inr == Decimal("6.75")


def test_cost_is_unknown_without_prices() -> None:
    stub = Stubber(client("bedrock-runtime"))
    stub.add_response("converse", answer())
    assert ask(stub).cost_inr is None


@pytest.mark.parametrize(
    ("text", "stop", "why"),
    [
        ("{}", "max_tokens", "max_tokens"),
        ("{}", "content_filtered", "content_filtered"),
        ('{"pages": [', "end_turn", "not JSON"),
        ("[]", "end_turn", "not a JSON object"),
    ],
)
def test_unusable_answers(text: str, stop: str, why: str) -> None:
    stub = Stubber(client("bedrock-runtime"))
    stub.add_response("converse", answer(text, stop))
    with pytest.raises(LlmError, match=why):
        ask(stub)


def test_errors_do_not_repeat_the_request() -> None:
    stub = Stubber(client("bedrock-runtime"))
    stub.add_client_error("converse", "ValidationException", "Geeta Menon is not valid")
    with pytest.raises(LlmError) as error:
        ask(stub)
    assert str(error.value) == "ValidationException"
