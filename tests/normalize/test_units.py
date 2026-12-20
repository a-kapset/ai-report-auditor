import pytest

from auditor.normalize import normalize_unit


@pytest.mark.parametrize(
    "raw", ["м2", "м²", "кв.м.", "кв. м", " кв.м ", "КВ.\u00a0М.", "кв.\u202fм.", "М2"]
)
def test_normalizes_square_meters_to_one_unit(raw: str) -> None:
    """Квадратные метры приводятся к одной единице."""
    assert normalize_unit(raw) == "м²"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" см2 ", "см2"),
        ("кв. км.", "кв. км."),
        ("\u00a0шт.\u00a0", "шт."),
        ("чел.\u00a0ч", "чел.\u00a0ч"),
        ("м", "м"),
        ("m2", "m2"),
    ],
)
def test_keeps_other_units(raw: str, expected: str) -> None:
    """Другие единицы сохраняются."""
    assert normalize_unit(raw) == expected


@pytest.mark.parametrize("raw", ["", " \t\u00a0"])
def test_rejects_empty_unit(raw: str) -> None:
    """Пустая единица отклоняется."""
    with pytest.raises(ValueError):
        normalize_unit(raw)


@pytest.mark.parametrize(
    "raw",
    ["кв.\tм.", "кв.\nм.", "кв.\rм.", "м\x002", "м\x7f2", "м\u200b2", "шт\u202e."],
)
def test_rejects_non_printable_char_inside_unit(raw: str) -> None:
    """Непечатаемый символ внутри единицы отклоняется."""
    with pytest.raises(ValueError):
        normalize_unit(raw)
