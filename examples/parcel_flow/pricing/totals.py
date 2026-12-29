"""Apply quantity pricing rules."""

from decimal import Decimal


UNIT_PRICES = {"MUG-01": Decimal("14.00"), "TEE-02": Decimal("22.00")}


def volume_discount(quantity: int) -> Decimal:
    if quantity >= 10:
        return Decimal("0.90")
    return Decimal("1.00")


def calculate_total(sku: str, quantity: int) -> Decimal:
    """Calculate the line total after quantity discounts."""
    return UNIT_PRICES[sku] * quantity * volume_discount(quantity)
