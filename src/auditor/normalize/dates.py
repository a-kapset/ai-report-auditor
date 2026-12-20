"""Разбор календарных дат и периодов, написанных в документе."""

import re
from calendar import monthrange
from datetime import date

from auditor.models import DateRange
from auditor.normalize.months import parse_month

_YEAR = r"[0-9]{4}|[0-9]{2}"
_SPACE = r"[ \t\u00a0\u202f]"
_WORD = r"[^\W\d_]+"
_NUMERIC_DATE = re.compile(
    rf"(?P<day>[0-9]{{1,2}})(?P<separator>[./])(?P<month>[0-9]{{1,2}})"
    rf"(?:(?P=separator)(?P<year>{_YEAR}))?"
)
_ISO_DATE = re.compile(r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})")
_WORD_DATE = re.compile(
    rf"(?P<day>[0-9]{{1,2}}){_SPACE}+(?P<month>{_WORD})(?:{_SPACE}+(?P<year>{_YEAR}))?"
)
_MONTH = re.compile(rf"(?:за{_SPACE}+)?(?P<month>{_WORD})(?:{_SPACE}+(?P<year>{_YEAR}))?", re.I)
# Дефисы внутри даты ISO принадлежат границе периода.
_RANGE_BOUND = r"[0-9]{4}-[0-9]{2}-[0-9]{2}|[^–—-]+"
_DASH_RANGE = re.compile(
    rf"(?P<start>{_RANGE_BOUND}){_SPACE}*[-–—]{_SPACE}*(?P<end>{_RANGE_BOUND})"
)
# Общий месяц и четырёхзначный год справа. U+2010…U+2015 охватывают дефисы и тире.
_SHARED_MONTH_RANGE = re.compile(
    rf"(?P<start>[0-9]{{1,2}}){_SPACE}*[-\u2010-\u2015\u2212]{_SPACE}*"
    rf"(?P<end>[0-9]{{1,2}}(?:\.[0-9]{{1,2}}\.|{_SPACE}+{_WORD}{_SPACE}+)[0-9]{{4}})"
)
_FROM_TO = re.compile(rf"с{_SPACE}+(?P<start>.+?){_SPACE}+по{_SPACE}+(?P<end>.+)", re.I)
# Кавычки вокруг числа дня: «31» марта 2025.
_QUOTES = re.compile(r"[«»\"“”„]")
# «г.», «гг.», «год», «года» после четырёхзначного года, с пробелом или вплотную: 2025г.
_YEAR_SUFFIX = re.compile(rf"(?<=[0-9]{{4}}){_SPACE}*(?:года|год|гг?)\.?(?![^\W\d_])", re.I)


def _clean(raw: str) -> str:
    """Снимает с записи даты типографские кавычки и слово «год» после года.

    Args:
        raw: Запись даты или периода из документа.

    Returns:
        Запись без кавычек и без «г.» или «года» после четырёхзначного года.
    """
    return _YEAR_SUFFIX.sub("", _QUOTES.sub("", raw)).strip()


def _year_number(raw: str | None) -> int | None:
    """Раскрывает короткую запись года в пределах 2000–2099.

    Args:
        raw: Две или четыре цифры года либо `None`, когда год пропущен.

    Returns:
        Полный год или `None`.
    """
    if raw is None:
        return None
    return int(raw) + 2000 if len(raw) == 2 else int(raw)


def _date_parts(raw: str) -> tuple[int, int, int | None]:
    """Выделяет компоненты даты без подстановки года.

    Args:
        raw: Числовая дата или дата с русским названием месяца.

    Returns:
        День, номер месяца и полный год, если он указан.

    Raises:
        ValueError: Запись вне поддерживаемых форматов или месяц неоднозначен.
    """
    text = _clean(raw)
    for pattern in (_NUMERIC_DATE, _ISO_DATE, _WORD_DATE):
        match = pattern.fullmatch(text)
        if match is not None:
            month = match["month"]
            month_number = int(month) if month.isdecimal() else parse_month(month)
            return int(match["day"]), month_number, _year_number(match["year"])
    raise ValueError("Не удалось разобрать дату")


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    """Возвращает первую и последнюю даты календарного месяца.

    Args:
        year: Полный год.
        month: Номер месяца от 1 до 12.

    Returns:
        Границы месяца включительно.
    """
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _period_year(period: DateRange | None, month: int, day: int | None) -> int:
    """Выводит пропущенный год по границам переданного периода.

    В однолетнем периоде используется его год. При переходе через год ищет
    единственный год с подходящим днём или с пересечением целого месяца.

    Args:
        period: Известный период комплекта.
        month: Номер месяца.
        day: День месяца или `None` для целого месяца.

    Returns:
        Однозначно определённый год.

    Raises:
        ValueError: Период пропущен, перевёрнут или не даёт единственного года.
    """
    if period is None or period.start > period.end:
        raise ValueError("Для даты без года нужен корректный период")
    if period.start.year == period.end.year:
        return period.start.year

    resolved_year = None
    for year in range(period.start.year, period.end.year + 1):
        try:
            if day is None:
                start, end = _month_bounds(year, month)
            else:
                start = end = date(year, month, day)
        except ValueError:
            continue
        if start <= period.end and period.start <= end:
            if resolved_year is not None:
                raise ValueError("Период даёт несколько вариантов года")
            resolved_year = year
    if resolved_year is None:
        raise ValueError("В периоде нет подходящего года")
    return resolved_year


def _resolve_date(
    parts: tuple[int, int, int | None], period: DateRange | None, *, shared_year: int | None = None
) -> date:
    """Собирает дату с приоритетом явно записанного года.

    Args:
        parts: День, месяц и явно записанный год, если он есть.
        period: Контекст для даты без года.
        shared_year: Год, явно указанный у соседней границы диапазона.

    Returns:
        Календарная дата.

    Raises:
        ValueError: Дата невозможна или год не определяется однозначно.
    """
    day, month, year = parts
    if year is None:
        year = shared_year if shared_year is not None else _period_year(period, month, day)
    return date(year, month, day)


def parse_date(raw: str, *, period: DateRange | None = None) -> date:
    """Разбирает одну дату с номером месяца или с его русским названием.

    Поддерживает день перед месяцем с точками, косыми чертами или месяцем
    словом, а также полную дату ISO. Явный год сохраняется независимо от
    периода. Короткий год раскрывается в пределах 2000–2099. Кавычки вокруг
    дня («31» марта 2025) и «г.» или «года» после года пропускаются.

    Args:
        raw: Фрагмент с одной датой.
        period: Отчётный период. В пределах одного календарного года даёт год
            даже для даты за границами периода. При переходе через год для
            даты без года требуется единственное совпадение внутри периода.

    Returns:
        Календарная дата.

    Raises:
        ValueError: Фрагмент не разобран, дата невозможна или год неоднозначен.
    """
    return _resolve_date(_date_parts(raw), period)


def parse_date_range(raw: str, *, period: DateRange | None = None) -> DateRange:
    """Разбирает диапазон дат, один день или целый названный месяц.

    Границы разделяются дефисом, тире либо записываются как «с ... по ...».
    Кавычки вокруг дня и «г.» после года пропускаются, как в `parse_date`.
    В записях «16–17.05.2026» и «16–17 мая 2026» месяц и год общие.
    Единственный явный год в диапазоне относится к обеим границам. Переход
    через Новый год задают двумя явными годами или двумя датами без года с
    однозначным контекстом. Целый месяц сохраняет свои календарные границы.

    Args:
        raw: Фрагмент с одним периодом.
        period: Отчётный период для вывода пропущенного года. Для названного
            месяца в периоде через Новый год требуется пересечение ровно
            с одним календарным месяцем с таким названием.

    Returns:
        Общая модель периода с обеими границами включительно.

    Raises:
        ValueError: Фрагмент не разобран, границы перепутаны или год неоднозначен.
    """
    text = _clean(raw)
    shared = _SHARED_MONTH_RANGE.fullmatch(text)
    bounds = shared or _FROM_TO.fullmatch(text) or _DASH_RANGE.fullmatch(text)
    if bounds is not None:
        end_parts = _date_parts(bounds["end"])
        start_parts = (
            (int(bounds["start"]), end_parts[1], None)
            if shared is not None
            else _date_parts(bounds["start"])
        )
        start = _resolve_date(start_parts, period, shared_year=end_parts[2])
        end = _resolve_date(end_parts, period, shared_year=start_parts[2])
        if start > end:
            raise ValueError("Начало периода позже конца")
        return DateRange(start=start, end=end)

    month_match = _MONTH.fullmatch(text)
    if month_match is not None:
        month = parse_month(month_match["month"])
        year = _year_number(month_match["year"])
        if year is None:
            year = _period_year(period, month, day=None)
        start, end = _month_bounds(year, month)
        return DateRange(start=start, end=end)

    day = parse_date(text, period=period)
    return DateRange(start=day, end=day)
