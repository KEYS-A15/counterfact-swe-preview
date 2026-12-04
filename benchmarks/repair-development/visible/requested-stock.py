from shop.inventory import available


def test_nonpositive_request_is_unavailable():
    assert available(3, 0) is False
