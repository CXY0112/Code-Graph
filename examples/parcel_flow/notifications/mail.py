"""Create a confirmation message for a saved order."""


def send_confirmation(email: str, receipt: dict) -> str:
    """Format the confirmation for the example application."""
    order_id = receipt["id"]
    return f"Order {order_id} for {email}"
