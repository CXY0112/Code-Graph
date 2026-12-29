"""Coordinate stock, pricing, storage, and the order confirmation."""

from notifications.mail import send_confirmation
from pricing.totals import calculate_total
from stock.inventory import reserve_stock
from storage.repository import save_order


def create_order(sku: str, quantity: int, email: str) -> dict:
    """Reserve inventory, price the order, and return a saved receipt."""
    reserve_stock(sku, quantity)
    total = calculate_total(sku, quantity)
    receipt = save_order(sku, quantity, total)
    send_confirmation(email, receipt)
    return receipt
