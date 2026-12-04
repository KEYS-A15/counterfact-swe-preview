from shop.pricing import discounted_total
from shop.report import receipt_line
from shop.service import checkout_total


def test_over_discount_is_floored_through_all_callers():
    assert discounted_total(4, 7) == 0
    assert checkout_total(4, 7) == 0
    assert receipt_line(4, 7) == "Total: 0.00"


def test_ordinary_and_exact_discounts():
    assert discounted_total(10, 2.5) == 7.5
    assert discounted_total(4, 4) == 0
