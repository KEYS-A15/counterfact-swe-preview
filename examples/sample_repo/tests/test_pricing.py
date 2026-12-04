from shop.pricing import discounted_total


def test_discounted_total() -> None:
    assert discounted_total(10, 2) == 8
