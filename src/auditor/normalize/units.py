"""Приведение вариантов записи единиц измерения к общей форме."""

import re

_SQUARE_METRE = re.compile(r"м[2²]|кв\.[ \u00a0\u202f]*м\.?")


def normalize_unit(raw: str) -> str:
    """Объединяет варианты записи квадратного метра.

    Для остальных единиц сохраняет запись после удаления пробелов по краям.
    Внутри записи допустимы обычный, неразрывный и узкий неразрывный пробелы.

    Args:
        raw: Единица измерения так, как она указана в документе.

    Returns:
        «м²» для квадратного метра или исходная запись другой единицы.

    Raises:
        ValueError: Единица измерения пуста или содержит непечатаемый символ внутри.
    """
    unit = raw.strip()
    if not unit:
        raise ValueError("Единица измерения пуста")
    if any(not char.isprintable() and char not in "\u00a0\u202f" for char in unit):
        raise ValueError("Непечатаемый символ в единице измерения")
    if _SQUARE_METRE.fullmatch(unit.lower()):
        return "м²"
    return unit
