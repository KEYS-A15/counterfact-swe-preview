"""Checkout orchestration."""

from shop.pricing import discounted_total


def checkout_total(subtotal: float, discount: float) -> float:
    return discounted_total(subtotal, discount)
