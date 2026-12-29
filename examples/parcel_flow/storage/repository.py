"""Keep the demo's orders and inventory in memory."""

from decimal import Decimal


STOCK = {"MUG-01": 30, "TEE-02": 20}
ORDERS = []


def load_stock(sku: str) -> int:
    return STOCK.get(sku, 0)


def write_stock(sku: str, count: int) -> None:
    STOCK[sku] = count


def save_order(sku: str, quantity: int, total: Decimal) -> dict:
    """Store an order and return its receipt."""
    receipt = {"id": len(ORDERS) + 1, "sku": sku, "quantity": quantity, "total": total}
    ORDERS.append(receipt)
    return receipt
