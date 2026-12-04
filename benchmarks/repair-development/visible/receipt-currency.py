from shop.report import receipt_line


def test_currency_comes_after_label():
    assert receipt_line(10, 2, currency="$") == "Total: $8.00"
