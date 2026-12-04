from shop.inventory import available


def test_available() -> None:
    assert available(1)
