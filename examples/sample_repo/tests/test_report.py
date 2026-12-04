from shop.report import receipt_line


def test_receipt_line() -> None:
    assert receipt_line(10, 2) == "Total: 8.00"
