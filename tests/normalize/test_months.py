import pytest

from auditor.normalize import parse_month

_MONTH_CASES = [
    (1, ("январь", "января", "январю", "январь", "январём", "январе")),
    (2, ("февраль", "февраля", "февралю", "февраль", "февралём", "феврале")),
    (3, ("март", "марта", "марту", "март", "мартом", "марте")),
    (4, ("апрель", "апреля", "апрелю", "апрель", "апрелем", "апреле")),
    (5, ("май", "мая", "маю", "май", "маем", "мае")),
    (6, ("июнь", "июня", "июню", "июнь", "июнем", "июне")),
    (7, ("июль", "июля", "июлю", "июль", "июлем", "июле")),
    (8, ("август", "августа", "августу", "август", "августом", "августе")),
    (9, ("сентябрь", "сентября", "сентябрю", "сентябрь", "сентябрём", "сентябре")),
    (10, ("октябрь", "октября", "октябрю", "октябрь", "октябрём", "октябре")),
    (11, ("ноябрь", "ноября", "ноябрю", "ноябрь", "ноябрём", "ноябре")),
    (12, ("декабрь", "декабря", "декабрю", "декабрь", "декабрём", "декабре")),
]


@pytest.mark.parametrize(
    ("raw", "expected"), [(word, month) for month, forms in _MONTH_CASES for word in forms]
)
def test_parses_month_names_in_six_cases(raw: str, expected: int) -> None:
    """Названия месяцев разбираются в шести падежах."""
    assert parse_month(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [("  ДЕКАБРЕМ  ", 12), ("ИюНя", 6), ("июля", 7)])
def test_exact_form_has_priority_and_is_case_insensitive(raw: str, expected: int) -> None:
    """Точная форма имеет приоритет и не зависит от регистра."""
    assert parse_month(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [("декабь", 12), ("декаабрь", 12), ("сеитября", 9)])
def test_accepts_single_unambiguous_typo_in_month(raw: str, expected: int) -> None:
    """Одна однозначная опечатка в месяце принимается."""
    assert parse_month(raw) == expected


@pytest.mark.parametrize("raw", ["июь", "июхя"])
def test_rejects_typo_when_several_months_fit(raw: str) -> None:
    """Опечатка отклоняется, если подходят несколько месяцев."""
    with pytest.raises(ValueError):
        parse_month(raw)


@pytest.mark.parametrize("raw", ["дкеабрь", "декаб", "дек@брь", "1 декабря", "сен.", "", " "])
def test_rejects_entry_outside_single_name_format(raw: str) -> None:
    """Запись вне формата одного названия отклоняется."""
    with pytest.raises(ValueError):
        parse_month(raw)
