from decimal import Decimal

from app.settings import Settings


def cost_inr(settings: Settings, input_tokens: int, output_tokens: int) -> Decimal | None:
    """None when no prices are configured. Rupee prices win over dollar prices."""
    s = settings
    if s.llm_inr_per_m_input is not None and s.llm_inr_per_m_output is not None:
        price_in, price_out, rate = s.llm_inr_per_m_input, s.llm_inr_per_m_output, Decimal(1)
    elif not (s.llm_usd_per_m_input is None or s.llm_usd_per_m_output is None or s.usd_inr is None):
        price_in, price_out, rate = s.llm_usd_per_m_input, s.llm_usd_per_m_output, s.usd_inr
    else:
        return None
    total = input_tokens * price_in + output_tokens * price_out
    return (total / 1_000_000 * rate).quantize(Decimal("0.0001"))
