"""Общие подтверждённые даты и основания для сверки периодов."""

import re

from auditor.models import Compared, DateRange, Entity, Evidence, Kit, PrimaryDoc, Sourced
from auditor.normalize import parse_month

# Только точное название. Нечёткий parse_month сам по себе принимает «чай» за «май».
_MONTH = re.compile(
    r"\b(?:январь|февраль|март|апрель|май|июнь|июль|август|сентябрь|октябрь|ноябрь|декабрь)\b",
    re.IGNORECASE,
)
_AFTER_MONTH = re.compile(
    r"(?:\s+([1-9][0-9]{3})\s*(?:года|г\.?)?)?\s*(?:$|[.,;)](?!\s*\d))", re.IGNORECASE
)


def confirmed[T](field: Sourced[T], owner: Entity | None = None) -> tuple[T, Evidence] | None:
    """Возвращает значение с цитатой его документа и страницы."""
    value, evidence = field.value, field.evidence
    if (
        field.status != "grounded"
        or value is None
        or evidence is None
        or not evidence.quote.strip()
    ):
        return None
    if owner is not None and (
        evidence.doc_id != owner.doc_id or not owner.page_from <= evidence.page <= owner.page_to
    ):
        return None
    return value, evidence


def confirmed_period(
    field: Sourced[DateRange],
    owner: Entity | None = None,
) -> tuple[DateRange, Evidence] | None:
    """Возвращает подтверждённый интервал с календарно согласованными границами."""
    source = confirmed(field, owner)
    if source is not None and source[0].start <= source[0].end:
        return source
    return None


def range_text(period: DateRange) -> str:
    """Показывает обе даты с годом, сохраняя различие одноимённых месяцев."""
    return f"{period.start:%d.%m.%Y}–{period.end:%d.%m.%Y}"


def reporting_period(kit: Kit) -> tuple[DateRange, Compared] | None:
    """Возвращает период комплекта с исходным основанием и без вымышленного ID."""
    source = confirmed_period(kit.meta.period)
    if source is None:
        return None
    period, evidence = source
    if not any(
        doc.doc_id == evidence.doc_id and any(page.number == evidence.page for page in doc.pages)
        for doc in kit.documents
    ):
        return None
    return period, Compared(label="Период комплекта", value=range_text(period), evidence=evidence)


def _explicit_month(text: str) -> tuple[int, int | None] | None:
    """Читает единственное «за ноябрь» с необязательным четырёхзначным годом."""
    matches = list(_MONTH.finditer(text))
    if len(matches) != 1:
        return None
    [month] = matches
    if not re.search(r"\bза\s+$", text[: month.start()], re.IGNORECASE):
        return None
    suffix = _AFTER_MONTH.match(text, month.end())
    if suffix is None:
        return None
    return parse_month(month[0]), int(suffix[1]) if suffix[1] else None


def purpose_month(payment: PrimaryDoc, period: DateRange) -> tuple[bool, Compared] | None:
    """Сверяет явный месяц при пустом periods, сохраняя цитату и не дописывая год."""
    if payment.kind != "payment_order" or payment.periods:
        return None
    if (period.start.year, period.start.month) != (period.end.year, period.end.month):
        return None
    source = confirmed(payment.purpose, payment)
    if source is None:
        return None
    text, evidence = source
    named = _explicit_month(text)
    if named is None or named != _explicit_month(evidence.quote):
        return None
    month, year = named
    agrees = month == period.start.month and year in (None, period.start.year)
    return agrees, Compared(
        label="Назначение платежа", value=text, evidence=evidence, entity_id=payment.id
    )
