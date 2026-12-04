"""Customer-facing receipt summary."""

from shop.service import checkout_total


def receipt_line(subtotal: float, discount: float) -> str:
    return f"Total: {checkout_total(subtotal, discount):.2f}"
