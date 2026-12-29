"""Turn checkout input into a request for the order workflow."""

from orders.service import create_order


def checkout(sku: str, quantity: int, email: str) -> dict:
    """Create an order from values received at the application boundary."""
    validated_quantity = validate_quantity(quantity)
    return create_order(sku, validated_quantity, email)


def validate_quantity(quantity: int) -> int:
    if quantity < 1:
        raise ValueError("Choose at least one item")
    return quantity
