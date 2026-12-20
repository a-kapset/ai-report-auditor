"""G01: даты и периоды на изображениях вне периода комплекта или срока мероприятия."""

from datetime import date

from auditor.checks.image_stamps import stamp_finding
from auditor.checks.registry import check
from auditor.config import RuleParams
from auditor.models import Compared, DateRange, Figure, Finding, Kit, Sourced, Stamp

_CHECK_ID = "G01_image_dates"


@check(id=_CHECK_ID, type="G", needs=["figures"], optional=["period", "event_window"])
def image_dates(kit: Kit, params: RuleParams) -> list[Finding]:
    """Ищет на изображениях даты вне срока и периоды вне периода комплекта.

    Каждое изображение (`Figure`) проверяется отдельно. Штамп-период сверяется
    с периодом комплекта и нарушает правило, только если лежит вне него
    целиком. Штамп-дата сверяется со сроком мероприятия, а без срока с
    периодом комплекта. Неподтверждённые период и срок не используются. Время
    и неразобранные записи G01 не смотрит: невозможные записи ищет G02.

    Args:
        kit: Комплект с изображениями и сроками.
        params: `suppress_if_inside` (по умолчанию выключен) гасит записи по
            изображению, на котором есть согласованная дата или период внутри
            своего окна; `disagreement_confidence` задаёт уверенность записи
            по несогласованному штампу.

    Returns:
        По записи на каждый штамп вне окна.
    """
    period = _grounded(kit.meta.period)
    window = _grounded(kit.meta.event_window) or period
    suppress = bool(params.get("suppress_if_inside", False))
    findings: list[Finding] = []
    for figure in kit.figures:
        outside: list[tuple[Stamp, Sourced[DateRange]]] = []
        inside = False
        for stamp in figure.stamps:
            reference = _reference(stamp, period, window)
            if reference is None or reference.value is None:
                continue
            if _within(stamp.value, reference.value):
                inside = inside or stamp.channels_agree
            else:
                outside.append((stamp, reference))
        if suppress and inside:
            continue
        findings.extend(
            _finding(figure, stamp, reference, reference is period, params)
            for stamp, reference in outside
        )
    return findings


def _grounded(field: Sourced[DateRange] | None) -> Sourced[DateRange] | None:
    """Возвращает поле, только если его значение подтверждено цитатой."""
    return field if field is not None and field.status == "grounded" else None


def _reference(
    stamp: Stamp,
    period: Sourced[DateRange] | None,
    window: Sourced[DateRange] | None,
) -> Sourced[DateRange] | None:
    """Выбирает окно, с которым сверяется штамп.

    Args:
        stamp: Штамп изображения.
        period: Подтверждённый период комплекта.
        window: Подтверждённый срок мероприятия, а без него период комплекта.

    Returns:
        Окно или `None`, если штамп G01 не проверяет либо окна нет.
    """
    if stamp.kind == "period" and isinstance(stamp.value, DateRange):
        return period
    if stamp.kind == "date" and isinstance(stamp.value, date):
        return window
    return None


def _within(value: object, window: DateRange) -> bool:
    """Проверяет, что дата внутри окна, а период пересекается с ним.

    Args:
        value: Дата или период штампа.
        window: Окно сверки.

    Returns:
        `True`, если правило не нарушено.
    """
    if isinstance(value, DateRange):
        return value.end >= window.start and value.start <= window.end
    assert isinstance(value, date)
    return window.start <= value <= window.end


def _finding(
    figure: Figure,
    stamp: Stamp,
    reference: Sourced[DateRange],
    is_period: bool,
    params: RuleParams,
) -> Finding:
    """Собирает запись по штампу вне окна.

    Args:
        figure: Изображение.
        stamp: Штамп вне окна.
        reference: Окно сверки с основанием.
        is_period: Окно это период комплекта, а не срок мероприятия.
        params: Параметры проверки.

    Returns:
        Замечание со штампом и окном в `compared`.
    """
    assert reference.value is not None
    span = f"{reference.value.start:%d.%m.%Y}–{reference.value.end:%d.%m.%Y}"
    label = "Период оказания услуг" if is_period else "Срок мероприятия"
    if stamp.kind == "period":
        message = f"Период «{stamp.raw}» на изображении целиком вне периода оказания услуг {span}."
    else:
        where = "периода оказания услуг" if is_period else "срока мероприятия"
        message = f"Дата «{stamp.raw}» на изображении вне {where} {span}."
    side = Compared(label=label, value=span, evidence=reference.evidence)
    return stamp_finding(_CHECK_ID, figure, stamp, message, params, [side])
