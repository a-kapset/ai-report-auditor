from itertools import product

import pytest

from auditor.normalize import normalize_number


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" № АВ-007 / 02 ", "AB-007/02"),
        ("№\u00a0А01\u202f/ 02", "A01/02"),
        ("ЗО-000", "30-000"),
        ("OоЗз", "0033"),
        ("АВЕКМНОРСТУХЗ", "ABEKMH0PCTYX3"),
        ("авекмнорстухз", "abekmh0pctyx3"),
        ("ФI-1/б.2", "ФI-1/б.2"),
        ("A–001(2)_б", "A–001(2)_б"),
        ("000", "000"),
    ],
)
def test_canonicalizes_number(raw: str, expected: str) -> None:
    """Номер канонизируется."""
    assert normalize_number(raw) == expected


@pytest.mark.parametrize(
    ("left", "right"),
    [("01", "1"), ("А9", "А8"), ("A-1", "A/1"), ("A1", "a1"), ("I1", "11")],
)
def test_keeps_differences_between_numbers(left: str, right: str) -> None:
    """Различия между номерами сохраняются."""
    assert normalize_number(left) != normalize_number(right)


@pytest.mark.parametrize("symbol", ["#", "@", "·", "Ж"])
def test_keeps_printable_char_outside_replacement_table(symbol: str) -> None:
    """Печатный символ вне таблицы замен сохраняется."""
    raw = f"A{symbol}01"
    assert normalize_number(raw) == raw


@pytest.mark.parametrize("symbol", ["\x00", "\u200b", "\u202e"])
def test_rejects_non_printable_char_inside_number(symbol: str) -> None:
    """Непечатаемый символ внутри номера отклоняется."""
    with pytest.raises(ValueError):
        normalize_number(f"A{symbol}01")


@pytest.mark.parametrize("raw", ["", " \u00a0 ", "№", "-", "A№1", "№№1", "1\t2", "1\n2"])
def test_rejects_empty_or_ambiguous_number(raw: str) -> None:
    """Пустой или неоднозначный номер отклоняется."""
    with pytest.raises(ValueError):
        normalize_number(raw)


def test_number_canonicalization_is_idempotent() -> None:
    """Канонизация номера идемпотентна."""
    for prefix, digits, punctuation in product(
        ("№ АЗ", "№ A3", "№ ОО", "№ 00"), ("0", "01", "123"), ("/", "-", ".")
    ):
        raw = f"{prefix} {punctuation} {digits}"
        normalized = normalize_number(raw)
        assert normalize_number(normalized) == normalized, raw


def test_adding_leading_zero_changes_number() -> None:
    """Добавление ведущего нуля меняет номер."""
    for prefix, digits in product(("", "А-", "A/"), ("0", "3", "009", "0123", "123456789")):
        raw = f"{prefix}{digits}"
        assert normalize_number(f"№ 0{raw}") != normalize_number(raw), raw


def test_allowed_variants_give_same_number() -> None:
    """Разрешённые варианты дают одинаковый номер."""
    for prefix, space, digits in product(
        ("A30", "А3O", "АЗО"), (" ", "\u00a0", "\u202f"), ("00", "01", "123")
    ):
        raw = f"№{space}{prefix}{space}/{space}{digits}"
        assert normalize_number(raw) == f"A30/{digits}", raw
