"""Сверка итогов акта или УПД, счёта и суммы к зачёту в ФО.

Отчёт группирует замечание по первой стороне сравнения. Если один итог
расходится с двумя согласованными между собой, он идёт первым. При равном
числе расхождений порядок «акт или УПД, счёт, ФО» даёт устойчивую привязку
замечания без предположения о том, какой документ содержит ошибку.
"""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from itertools import combinations

from auditor.checks.registry import check
from auditor.config import RuleParams
from auditor.models import Compared, DocHeader, Evidence, Finding, Kit

_CHECK_ID = "B01_totals"
_ROLES = (("act", "upd"), ("invoice",), ("fin_report",))
_LABELS = {
    "act": "Итог акта",
    "upd": "Итог УПД",
    "invoice": "Сумма счёта",
    "fin_report": "Принято к зачёту по ФО",
}


@dataclass(frozen=True)
class _Total:
    """Подтверждённый итог документа с валютой и исходной цитатой."""

    label: str
    value: Decimal
    currency: str
    evidence: Evidence
    entity_id: str


@check(id=_CHECK_ID, type="B", needs=["act_rows", "fin_rows"], optional=["invoice"])
def totals(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет попарно подтверждённые итоги в одной валюте.

    Для ФО используется только «принято к зачёту». Если одной стороне
    соответствуют несколько документов, она пропускается.

    Args:
        kit: Комплект с шапками документов и строками акта или УПД и ФО.
        params: `tolerance` задаёт включительный денежный допуск. При
            отсутствии параметра используется допуск 0,01.

    Returns:
        Одно замечание со всеми документами из расходящихся пар или пустой
        список.

    Raises:
        ValueError: Допуск задан неподдерживаемым типом, некорректной строкой,
            отрицательным либо неконечным числом.
    """
    raw_tolerance = params.get("tolerance", "0.01")
    if isinstance(raw_tolerance, bool) or not isinstance(raw_tolerance, (str, int, Decimal)):
        raise ValueError("Денежный допуск B01 задаётся точным десятичным числом")
    try:
        tolerance = Decimal(raw_tolerance)
    except InvalidOperation as exc:
        raise ValueError(
            'Некорректный денежный допуск B01. Укажите число с точкой, например "0.01".'
        ) from exc
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError("Денежный допуск B01 должен быть конечным и неотрицательным")

    available = [
        total for role in _ROLES if (total := _unique_total(kit.headers, role)) is not None
    ]
    differences: Counter[str] = Counter()
    for left, right in combinations(available, 2):
        if left.currency == right.currency and _differs(left.value, right.value, tolerance):
            differences.update((left.entity_id, right.entity_id))
    if not differences:
        return []

    # Если расходятся две пары из трёх, их общая сторона идёт первой.
    # Устойчивая сортировка сохраняет порядок ролей при равенстве счётчиков.
    available.sort(key=lambda total: differences[total.entity_id], reverse=True)
    compared = [
        Compared(
            label=total.label,
            value=_money(total.value),
            evidence=total.evidence,
            entity_id=total.entity_id,
        )
        for total in available
        if total.entity_id in differences
    ]

    details = ", ".join(f"{side.label} {side.value}" for side in compared)
    image_only = any(
        side.evidence is not None and side.evidence.channel == "vlm" and not side.evidence.line_ids
        for side in compared
    )
    return [
        Finding(
            check_id=_CHECK_ID,
            message=f"Итоговые суммы расходятся. {details}.",
            confidence=1.0,
            compared=compared,
            bucket="manual" if image_only else None,
        )
    ]


def _unique_total(headers: list[DocHeader], kinds: tuple[str, ...]) -> _Total | None:
    """Возвращает подтверждённый итог единственного подходящего документа.

    Args:
        headers: Шапки документов комплекта.
        kinds: Виды документов, которые могут представлять сторону сравнения.

    Returns:
        Итог с исходным основанием или `None` при неоднозначности либо
        недостатке подтверждённых данных.
    """
    candidates = [header for header in headers if header.kind in kinds]
    if len(candidates) != 1:
        return None
    [header] = candidates
    sourced = header.total
    if (
        not header.currency.strip()
        or sourced.status != "grounded"
        or sourced.value is None
        or sourced.evidence is None
        or sourced.evidence.doc_id != header.doc_id
        or not header.page_from <= sourced.evidence.page <= header.page_to
    ):
        return None
    return _Total(_LABELS[header.kind], sourced.value, header.currency, sourced.evidence, header.id)


def _differs(left: Decimal, right: Decimal, tolerance: Decimal) -> bool:
    """Проверяет расхождение сумм без промежуточного округления.

    Args:
        left: Первая денежная сумма.
        right: Вторая денежная сумма в той же валюте.
        tolerance: Включительный денежный допуск.

    Returns:
        Признак превышения допуска.
    """
    lowest = min(value.adjusted() + 1 - len(value.as_tuple().digits) for value in (left, right))
    highest = max(left.adjusted(), right.adjusted())
    with localcontext(prec=highest - lowest + 2):
        return (left - right).copy_abs() > tolerance


def _money(value: Decimal) -> str:
    """Форматирует сумму с запятой и пробелами между разрядами.

    Args:
        value: Точное денежное значение.

    Returns:
        Сумма с двумя или более десятичными знаками. Значащие разряды
        после копеек сохраняются для сравнения с более точным допуском.
    """
    whole, _, fraction = format(value, ",f").partition(".")
    return f"{whole.replace(',', ' ')},{fraction.rstrip('0').ljust(2, '0')}"
