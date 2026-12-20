from datetime import date, timedelta
from itertools import product

import pytest

from auditor.extract.grounding import verify
from auditor.models import DateRange, Evidence, Sourced
from auditor.normalize import parse_date, parse_date_range
from tests.factories import found, make_parsed_doc

_NOVEMBER_2025 = DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30))
_NEW_YEAR = DateRange(start=date(2025, 12, 20), end=date(2026, 1, 10))
_TWO_YEARS = DateRange(start=date(2024, 1, 1), end=date(2025, 12, 31))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("03.07.25", date(2025, 7, 3)),
        ("3/7/2025", date(2025, 7, 3)),
        ("2026-01-15", date(2026, 1, 15)),
        (" 1\u00a0ДЕКАБРЯ\u202f2024 ", date(2024, 12, 1)),
        ("1 сеитября 2024", date(2024, 9, 1)),
        ("29.02.24", date(2024, 2, 29)),
        ("01/01/00", date(2000, 1, 1)),
        ("31.12.99", date(2099, 12, 31)),
    ],
)
def test_parses_date_with_explicit_year(raw: str, expected: date) -> None:
    """Дата с явным годом разбирается."""
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "period", "expected"),
    [
        ("15/12", _NOVEMBER_2025, date(2025, 12, 15)),
        ("1 декабря", _NOVEMBER_2025, date(2025, 12, 1)),
        ("31.10", _NOVEMBER_2025, date(2025, 10, 31)),
        ("29.12", _NEW_YEAR, date(2025, 12, 29)),
        ("3 января", _NEW_YEAR, date(2026, 1, 3)),
        ("29/02", _TWO_YEARS, date(2024, 2, 29)),
    ],
)
def test_infers_missing_year_from_period(raw: str, period: DateRange, expected: date) -> None:
    """Пропущенный год выводится из периода."""
    assert parse_date(raw, period=period) == expected


def test_explicit_year_and_month_kept_outside_period() -> None:
    """Явный год и месяц сохраняются вне периода."""
    assert parse_date("3/7/2024", period=_NOVEMBER_2025) == date(2024, 7, 3)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "15/12",
        "1 декабря",
        "31.04.2025",
        "29.02.2025",
        "00.01.2025",
        "02.13.2025",
        "01.01.0000",
        "03.07/25",
        "01.09.5",
        "01.01. 2025",
        "1 июь 2025",
        "1\nдекабря 2025",
        "1 декабря 2025 доставка",
        "01.01–10.01.2025",
    ],
)
def test_rejects_invalid_or_incomplete_date(raw: str) -> None:
    """Некорректная или неполная дата отклоняется."""
    with pytest.raises(ValueError):
        parse_date(raw)


@pytest.mark.parametrize(
    ("raw", "period"),
    [
        ("01.06", _NEW_YEAR),
        ("10 июня", _TWO_YEARS),
        ("29.02", _NOVEMBER_2025),
        ("15/12", DateRange(start=date(2025, 12, 31), end=date(2025, 12, 1))),
    ],
)
def test_rejects_date_when_period_year_ambiguous_or_impossible(raw: str, period: DateRange) -> None:
    """Дата отклоняется, если год из периода неоднозначен или невозможен."""
    with pytest.raises(ValueError):
        parse_date(raw, period=period)


@pytest.mark.parametrize(
    ("raw", "start", "end"),
    [
        ("01.11–30.11.2025", date(2025, 11, 1), date(2025, 11, 30)),
        ("01.11-30.11.25", date(2025, 11, 1), date(2025, 11, 30)),
        ("01.11.2025 — 30.11", date(2025, 11, 1), date(2025, 11, 30)),
        ("С 1 ноября по 30 ноября 2025", date(2025, 11, 1), date(2025, 11, 30)),
        ("16–17.05.2026", date(2026, 5, 16), date(2026, 5, 17)),
        ("16–17 мая 2026", date(2026, 5, 16), date(2026, 5, 17)),
        ("1-3.05.2026", date(2026, 5, 1), date(2026, 5, 3)),
        ("1 — 3 мая 2026", date(2026, 5, 1), date(2026, 5, 3)),
        ("28‑29 февраля 2024", date(2024, 2, 28), date(2024, 2, 29)),
        ("7−7.12.2026", date(2026, 12, 7), date(2026, 12, 7)),
        ("31.12.2025–02.01.2026", date(2025, 12, 31), date(2026, 1, 2)),
        ("2025-12-31-2026-01-02", date(2025, 12, 31), date(2026, 1, 2)),
        ("01.11.2025–01.11.2025", date(2025, 11, 1), date(2025, 11, 1)),
        ("2025-11-01", date(2025, 11, 1), date(2025, 11, 1)),
        ("за февраль 2024", date(2024, 2, 1), date(2024, 2, 29)),
        ("февраля 2025", date(2025, 2, 1), date(2025, 2, 28)),
        ("ноябрь 25", date(2025, 11, 1), date(2025, 11, 30)),
        ("декабрь 9999", date(9999, 12, 1), date(9999, 12, 31)),
    ],
)
def test_parses_period_boundaries_inclusively(raw: str, start: date, end: date) -> None:
    """Границы периода разбираются включительно."""
    result = parse_date_range(raw)

    assert isinstance(result, DateRange)
    assert (result.start, result.end) == (start, end)


@pytest.mark.parametrize(
    ("raw", "period", "start", "end"),
    [
        ("01.12–31.12", _NOVEMBER_2025, date(2025, 12, 1), date(2025, 12, 31)),
        ("31.12–02.01", _NEW_YEAR, date(2025, 12, 31), date(2026, 1, 2)),
        ("за октябрь", _NOVEMBER_2025, date(2025, 10, 1), date(2025, 10, 31)),
        ("за январь", _NEW_YEAR, date(2026, 1, 1), date(2026, 1, 31)),
        ("15/12", _NOVEMBER_2025, date(2025, 12, 15), date(2025, 12, 15)),
        ("01.11–30.11.2024", _NOVEMBER_2025, date(2024, 11, 1), date(2024, 11, 30)),
        ("за ноябрь 2024", _NOVEMBER_2025, date(2024, 11, 1), date(2024, 11, 30)),
    ],
)
def test_period_context_fills_missing_years(
    raw: str, period: DateRange, start: date, end: date
) -> None:
    """Контекст периода дополняет пропущенные годы."""
    assert parse_date_range(raw, period=period) == DateRange(start=start, end=end)


@pytest.mark.parametrize(
    ("raw", "period"),
    [
        ("", None),
        ("01.11–30.11", None),
        ("за ноябрь", None),
        ("30.11–01.11.2025", None),
        ("17–16.05.2026", None),
        ("28–29 февраля 2025", None),
        ("00–17 мая 2026", None),
        ("16–2026-05-17", None),
        ("16–17.05", None),
        ("31.12.2026–02.01.2026", None),
        ("31.12–02.01.2026", None),
        ("31.12–02.01.2026", _NEW_YEAR),
        ("с 01.11.2025 по", None),
        ("за октябрь и ноябрь 2025", None),
        ("29.02–02.03.2025", None),
        ("01.06–10.06", _TWO_YEARS),
        ("за июнь", _NEW_YEAR),
        ("за июнь", _TWO_YEARS),
    ],
)
def test_rejects_reversed_incomplete_or_ambiguous_period(
    raw: str, period: DateRange | None
) -> None:
    """Обратный, неполный или неоднозначный период отклоняется."""
    with pytest.raises(ValueError):
        parse_date_range(raw, period=period)


def test_period_serialized_inside_common_sourced_model() -> None:
    """Период сериализуется в составе общей модели Sourced."""
    raw = "01.11–30.11.2025"
    source = Sourced[DateRange](
        value=parse_date_range(raw),
        raw=raw,
        evidence=Evidence(doc_id="a1b2c3d4", page=1, quote=raw, channel="text"),
        status="grounded",
    )

    restored = Sourced[DateRange].model_validate_json(source.model_dump_json())

    assert restored == source
    assert isinstance(restored.value, DateRange)


def test_parsing_formatted_date_returns_original() -> None:
    """Разбор отформатированной даты возвращает исходную."""
    for year, offset in product((1900, 1999, 2000, 2024, 2025, 2099), range(365)):
        expected = date(year, 1, 1) + timedelta(days=offset)
        for raw in (
            expected.isoformat(),
            expected.strftime("%d.%m.%Y"),
            expected.strftime("%d/%m/%Y"),
        ):
            assert parse_date(raw, period=_NOVEMBER_2025) == expected, raw


def test_range_parsing_keeps_original_boundaries() -> None:
    """Разбор диапазона сохраняет исходные границы."""
    for year, month, days in product((1999, 2000, 2024, 2025), (1, 2, 11, 12), (0, 1, 28, 40, 365)):
        start = date(year, month, 1)
        end = start + timedelta(days=days)
        raw = f"{start.isoformat()} – {end.isoformat()}"

        assert parse_date_range(raw, period=_NOVEMBER_2025) == DateRange(start=start, end=end), raw


@pytest.mark.parametrize("raw", ["16–17.05.2026", "16–17 мая 2026"], ids=["numeric", "name"])
def test_grounds_shared_month_range_in_document(raw: str) -> None:
    """Цитата с общим месяцем и годом подтверждает обе границы периода."""
    quote = f"Период оказания услуг: {raw}"
    doc = make_parsed_doc([quote])
    expected = DateRange(start=date(2026, 5, 16), end=date(2026, 5, 17))
    candidate = Sourced[DateRange](
        value=expected, raw=raw, evidence=found(doc, quote), status="grounded"
    )

    result = verify(candidate, doc, period=_NOVEMBER_2025)

    assert (result.status, result.value, result.raw) == ("grounded", expected, raw)
    assert result.evidence is not None
    assert (result.evidence.quote, result.evidence.line_ids) == (quote, [1])
    assert result.evidence.bbox is not None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("«31» марта 2025", date(2025, 3, 31)),
        ("«5» мая 2025 г.", date(2025, 5, 5)),
        ("«30» ноября 2025г.", date(2025, 11, 30)),
        ("31 марта 2025 года", date(2025, 3, 31)),
        ("15.12.2025 г.", date(2025, 12, 15)),
    ],
)
def test_quoted_day_and_year_word_parsed(raw: str, expected: date) -> None:
    """Кавычки вокруг дня и «г.» или «года» после года не мешают разбору даты, как в актах."""
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "start", "end"),
    [
        ("с «01» ноября 2025г. по «30» ноября 2025г.", date(2025, 11, 1), date(2025, 11, 30)),
        ("с «01» марта 2025 г. по «31» марта 2025", date(2025, 3, 1), date(2025, 3, 31)),
        ("ноябрь 2025 г.", date(2025, 11, 1), date(2025, 11, 30)),
    ],
)
def test_quoted_period_bounds_parsed(raw: str, start: date, end: date) -> None:
    """Границы периода в кавычках и с «г.» вплотную к году разбираются."""
    assert parse_date_range(raw) == DateRange(start=start, end=end)


def test_quoted_day_without_year_takes_year_from_period() -> None:
    """Дата в кавычках без года берёт год из периода и без периода не разбирается."""
    july = DateRange(start=date(2025, 7, 1), end=date(2025, 7, 31))

    assert parse_date("«11» июля", period=july) == date(2025, 7, 11)
    with pytest.raises(ValueError):
        parse_date("«11» июля")


@pytest.mark.parametrize("raw", ["«32» марта 2025", "«31» марта 2025 город", "«31» фрукта 2025"])
def test_quoted_invalid_date_still_rejected(raw: str) -> None:
    """Кавычки не делают допустимой невозможную дату или запись с лишним словом."""
    with pytest.raises(ValueError):
        parse_date(raw)
