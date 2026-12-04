"""Pricing rules."""


def discounted_total(subtotal: float, discount: float) -> float:
    return subtotal - discount
