from shop.inventory import available


def test_quantity_boundaries():
    assert available(3, 3) is True
    assert available(3, 4) is False
    assert available(3, 0) is False
    assert available(3, -1) is False


def test_single_argument_calls_keep_their_behavior():
    assert available(1) is True
    assert available(0) is False
    assert available(-1) is False
