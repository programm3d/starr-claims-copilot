"""Checks the LLM setup with one small call: python -m app.llm.check

Sends a made-up page, never claim data. Costs about as much as reading one page.
"""

import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.extraction import vision
from app.llm.base import LlmError, ResidencyError
from app.llm.create import create_llm
from app.settings import Settings, get_settings

HINTS = {
    "SARVAM_API_KEY": "Create a key at dashboard.sarvam.ai and put it in .env.",
    "invalid_api_key_error": "SARVAM_API_KEY is wrong or was deleted.",
    "insufficient_quota_error": "The Sarvam account has no credit left.",
    "not_found_error": "Sarvam does not know this LLM_MODEL.",
    "NoCredentialsError": "Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY in .env.",
    "UnrecognizedClientException": "The access key is wrong or was deleted.",
    "InvalidSignatureException": "The secret key is wrong, or this computer's clock is off.",
    "AccessDeniedException": "If no other reason is given above, attach "
    "deploy/bedrock-policy.json to the user and check the account's payment method. The first "
    "call can need 15 minutes.",
    "ResourceNotFoundException": "LLM_MODEL is not a known profile in this region.",
    "ValidationException": "The model refused the request. Check LLM_MODEL.",
    "ThrottlingException": "Quota reached. See Service Quotas, Amazon Bedrock, in ap-south-1.",
}
TEXT = (
    "FINAL BILL\nBill No: TEST/001\nPatient Name: Asha Rao\nRoom rent   5,000.00\nTOTAL   5,000.00"
)


def run(settings: Settings) -> str:
    llm = create_llm(settings)
    if llm is None:
        return "LLM_PROVIDER is none, so nothing was called."
    image = Image.new("RGB", (900, 500), "white")
    ImageDraw.Draw(image).text((60, 60), TEXT, "black", ImageFont.load_default(36), spacing=24)
    scan = np.asarray(image, dtype=np.uint8)
    readings, (reply,) = vision.read(llm, [("test", lambda: scan, 0, 0.0)])
    page = readings.get("test")
    name = page.fields.get("name") if page else None
    if name is None or name.text != "Asha Rao":
        raise LlmError("it answered, but did not read the test page")
    return (
        f"OK. {reply.model_id} read the test page.\n"
        f"{reply.latency_ms / 1000:.1f} s, {reply.input_tokens} tokens in, "
        f"{reply.output_tokens} out, cost in rupees: {reply.cost_inr or 'prices not set'}"
    )


def main() -> None:
    try:
        print(run(get_settings()))
    except (LlmError, ResidencyError, ValueError) as exc:
        hint = next((text for code, text in HINTS.items() if code in str(exc)), "")
        # Safe to show only because the page is made up: a provider may repeat parts of a request.
        reason = f"The provider says: {exc.__cause__}" if exc.__cause__ else ""
        sys.exit("\n".join(filter(None, (f"FAILED: {exc}", reason, hint))))


if __name__ == "__main__":
    main()
