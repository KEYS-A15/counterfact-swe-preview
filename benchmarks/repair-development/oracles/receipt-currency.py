import pytest

from shop.report import receipt_line


def test_currency_prefix_and_formatting():
    assert receipt_line(10, 2.5, currency="$") == "Total: $7.50"
    assert receipt_line(10, 2, currency="USD ") == "Total: USD 8.00"
    with pytest.raises(TypeError):
        receipt_line(10, 2, "$")


def test_default_output_is_preserved():
    assert receipt_line(10, 2) == "Total: 8.00"
