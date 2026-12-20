from datetime import date
from decimal import Decimal

import pytest

from eval.gen.fmt import format_amount, format_date, format_qty


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("0"), "0,00"),
        (Decimal("45"), "45,00"),
        (Decimal("999.99"), "999,99"),
        (Decimal("1000"), "1 000,00"),
        (Decimal("1234.5"), "1 234,50"),
        (Decimal("122500"), "122 500,00"),
        (Decimal("1234567.891"), "1 234 567,89"),
        (Decimal("0.005"), "0,01"),
    ],
)
def test_amount_written_with_group_spaces_and_comma(value, expected):
    """Сумма пишется с пробелами между разрядами и запятой."""
    assert format_amount(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("12"), "12"),
        (Decimal("500"), "500"),
        (Decimal("2.5"), "2,5"),
        (Decimal("1500"), "1 500"),
    ],
)
def test_quantity_written_without_extra_zeros(value, expected):
    """Количество пишется без лишних нулей."""
    assert format_qty(value) == expected


def test_date_written_with_dots():
    """Дата пишется через точки."""
    assert format_date(date(2026, 10, 1)) == "01.10.2026"
