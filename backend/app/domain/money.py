"""Rupee rounding and display."""

from decimal import ROUND_HALF_UP, Decimal


def rupees(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal(1), ROUND_HALF_UP)


def money(amount: Decimal) -> str:
    """₹ with Indian digit grouping: 1234567 is ₹12,34,567."""
    digits = str(int(rupees(amount)))
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join([*groups, tail])
