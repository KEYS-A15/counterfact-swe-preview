from shop.service import checkout_total


def test_checkout_total() -> None:
    assert checkout_total(10, 2) == 8
