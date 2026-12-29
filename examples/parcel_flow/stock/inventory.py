"""Check and reserve stock for catalog items."""

from storage.repository import load_stock, write_stock


def reserve_stock(sku: str, quantity: int) -> None:
    """Decrement stock after checking availability."""
    count = load_stock(sku)
    if count < quantity:
        raise ValueError("Insufficient stock")
    write_stock(sku, count - quantity)
