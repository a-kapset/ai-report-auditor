"""Запись сумм, количеств и дат так, как их пишут в русских документах.

Разряды разделяются обычным пробелом, дробная часть отделяется запятой.
Нормализатор (задача 3.3) должен читать этот формат, поэтому генератор
пишет суммы одинаково во всех документах комплекта.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

KOPECK = Decimal("0.01")
"""Точность денежных сумм."""


def format_amount(value: Decimal) -> str:
    """Записывает денежную сумму с копейками.

    Args:
        value: Сумма в рублях; округляется до копеек по правилу «половина вверх».

    Returns:
        Строка вида «1 234 567,89».
    """
    rounded = value.quantize(KOPECK, rounding=ROUND_HALF_UP)
    whole, fraction = f"{abs(rounded):f}".split(".")
    sign = "-" if rounded < 0 else ""
    return f"{sign}{_group(whole)},{fraction}"


def format_qty(value: Decimal) -> str:
    """Записывает количество без лишних нулей в дробной части.

    Args:
        value: Количество.

    Returns:
        Строка вида «1 500» или «2,5».
    """
    whole, _, fraction = f"{value.normalize():f}".partition(".")
    return f"{_group(whole)},{fraction}" if fraction else _group(whole)


def format_date(value: date) -> str:
    """Записывает дату в виде «ДД.ММ.ГГГГ».

    Args:
        value: Дата.

    Returns:
        Строка вида «01.10.2026».
    """
    return value.strftime("%d.%m.%Y")


def _group(digits: str) -> str:
    """Разбивает целую часть числа на группы по три цифры.

    Args:
        digits: Цифры целой части без знака.

    Returns:
        Цифры, разделённые пробелами по разрядам.
    """
    groups = []
    while len(digits) > 3:
        groups.append(digits[-3:])
        digits = digits[:-3]
    groups.append(digits)
    return " ".join(reversed(groups))
