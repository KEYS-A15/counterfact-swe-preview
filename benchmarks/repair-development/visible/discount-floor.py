from shop.pricing import discounted_total


def test_over_discount_stops_at_zero():
    assert discounted_total(4, 7) == 0
