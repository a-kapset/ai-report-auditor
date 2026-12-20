from decimal import Decimal, localcontext
from itertools import product

import pytest

from auditor.normalize import parse_amount


@pytest.mark.parametrize(
    ("raw", "value", "currency"),
    [
        ("123 428-57", "123428.57", "RUB"),
        ("250000,00", "250000.00", "RUB"),
        ("892,169.33", "892169.33", "RUB"),
        ("RMB 892,169.33", "892169.33", "CNY"),
        ("CNY 0,01", "0.01", "CNY"),
        (" rub 3.50 ", "3.50", "RUB"),
        ("1\u00a0234\u202f567,89", "1234567.89", "RUB"),
        ("1.234.567,89", "1234567.89", "RUB"),
        ("1,234,567", "1234567", "RUB"),
        ("1.234.567", "1234567", "RUB"),
        ("1 234", "1234", "RUB"),
        ("-1 234-56", "-1234.56", "RUB"),
        ("rmb\u00a0-0.01", "-0.01", "CNY"),
        ("0", "0", "RUB"),
        ("4 321,50 CNY", "4321.50", "CNY"),
        ("1,00 RMB", "1.00", "CNY"),
        ("2 345 678,00 руб.", "2345678.00", "RUB"),
        ("2 345 678,00 руб", "2345678.00", "RUB"),
        ("1 500,00 ₽", "1500.00", "RUB"),
        ("1 500,00 Руб.", "1500.00", "RUB"),
        ("1 500,00 РУБ", "1500.00", "RUB"),
    ],
)
def test_parses_money_format(raw: str, value: str, currency: str) -> None:
    """Денежный формат разбирается."""
    amount, actual_currency = parse_amount(raw)
    assert isinstance(amount, Decimal)
    assert (amount, actual_currency) == (Decimal(value), currency)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "  ",
        "RMB",
        "NaN",
        "-Infinity",
        "RUB Inf",
        "1e3",
        "1.20E+2",
        "1_000,00",
        "12 34,56",
        "1234 567,89",
        "1  234,56",
        "1,23,456.78",
        "1,234 567.89",
        "1,234,56",
        "1,234",
        "1.234",
        "1234,567",
        "7,5",
        "1234,00 остаток",
        "RUB\n1,00",
        "1\n234,56",
        "XYZ 1,00",
        "1,00 XYZ",
        "RUB 1,00 RUB",
        "1,00 рублей",
        "１２,３０",
        "--1,00",
    ],
)
def test_rejects_ambiguous_or_invalid_amount(raw: str) -> None:
    """Неоднозначная или некорректная сумма отклоняется."""
    with pytest.raises(ValueError):
        parse_amount(raw)


def test_takes_currency_from_context_when_absent_in_amount() -> None:
    """Валюта берётся из контекста, если в сумме её нет."""
    assert parse_amount("12,34", default_currency="RMB") == (Decimal("12.34"), "CNY")


def test_explicit_currency_overrides_context_currency() -> None:
    """Явная валюта важнее валюты из контекста."""
    assert parse_amount("RUB 12,34", default_currency="CNY") == (Decimal("12.34"), "RUB")


def test_rejects_unknown_context_currency() -> None:
    """Неизвестная валюта из контекста отклоняется."""
    with pytest.raises(ValueError):
        parse_amount("12,34", default_currency="XYZ")


def test_decimal_context_precision_does_not_round_amount() -> None:
    """Точность контекста Decimal не округляет сумму."""
    with localcontext() as context:
        context.prec = 2
        amount, _ = parse_amount("123456789012345678901234567890.07")
    assert amount == Decimal("123456789012345678901234567890.07")


@pytest.mark.parametrize(
    ("grouping", "separator", "prefix", "currency"),
    [
        ("", ",", "", "RUB"),
        (" ", "-", "", "RUB"),
        ("\u202f", ",", "RUB ", "RUB"),
        (",", ".", "RMB ", "CNY"),
        (".", ",", "CNY ", "CNY"),
    ],
)
def test_parsing_formatted_amount_returns_original(
    grouping: str, separator: str, prefix: str, currency: str
) -> None:
    """Разбор отформатированной суммы возвращает исходную."""
    values = {
        sign * (whole * 100 + cents)
        for whole, cents, sign in product((0, 1, 999, 1000, 10**12), (0, 1, 57, 99), (-1, 1))
    }
    for value in sorted(values):
        whole, cents = divmod(abs(value), 100)
        formatted_whole = format(whole, ",d").replace(",", grouping)
        sign = "-" if value < 0 else ""
        raw = f"{prefix}{sign}{formatted_whole}{separator}{cents:02d}"
        assert parse_amount(raw) == (Decimal(value) / 100, currency), raw
