"""Попарное сравнение реквизитов договора из шапок документов."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from itertools import combinations
from typing import Literal

from auditor.checks.registry import check
from auditor.config import RuleParams
from auditor.models import Compared, DocHeader, Evidence, Finding, Kit, Sourced

type _Side = Literal["left", "right"]
_CHECK_ID = "B07_contract_details"
_HEADER_LABELS = {
    "act": "акт",
    "upd": "УПД",
    "invoice": "счёт",
    "content_report": "содержательный отчёт",
    "fin_report": "финансовый отчёт",
}
_HEADER_ORDER = {kind: index for index, kind in enumerate(_HEADER_LABELS)}


@dataclass(frozen=True)
class _FieldComparison[T]:
    """Результат сравнения одного реквизита с исходными полями обеих сторон."""

    left: Sourced[T]
    right: Sourced[T]
    missing_series_on: _Side | None = None

    @property
    def kind(self) -> Literal["equal", "different", "missing_series_letter"]:
        """Возвращает вид сравнения нормализованных значений."""
        if self.missing_series_on is not None:
            return "missing_series_letter"
        return "equal" if self.left.value == self.right.value else "different"

    @property
    def has_vlm_without_lines(self) -> bool:
        """Проверяет, есть ли основание с изображения без привязки к строкам."""
        return any(
            evidence is not None and evidence.channel == "vlm" and not evidence.line_ids
            for evidence in (self.left.evidence, self.right.evidence)
        )


@dataclass(frozen=True)
class _HeaderComparison:
    """Независимые результаты сверки номера и даты договора."""

    contract_number: _FieldComparison[str] | None
    contract_date: _FieldComparison[date] | None


@check(id=_CHECK_ID, type="B", optional=tuple(_HEADER_LABELS))
def contract_details(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет подтверждённые реквизиты договора между всеми шапками.

    Порядок шапок задаёт только группировку замечаний. Реквизиты одного вида
    документа не считаются эталоном для других.

    Args:
        kit: Комплект с извлечёнными шапками документов.
        params: Настройки правила. Дополнительных параметров у сверки нет.

    Returns:
        Замечания об отличиях номера или даты с основаниями двух шапок.
    """
    headers = sorted(
        kit.headers,
        key=lambda item: (_HEADER_ORDER[item.kind], item.doc_id, item.page_from, item.id),
    )
    findings = []
    for left, right in combinations(headers, 2):
        if left.id != right.id:
            findings.extend(_pair_findings(left, right))
    return findings


def _pair_findings(left: DocHeader, right: DocHeader) -> list[Finding]:
    """Формирует замечания одной пары по её подтверждённым полям.

    Args:
        left: Первая шапка в устойчивом порядке отчёта.
        right: Вторая шапка в устойчивом порядке отчёта.

    Returns:
        Расхождения по одной паре, объединённые в пределах одной категории.
    """
    comparison = _compare_headers(left, right)
    fields = (("Номер", comparison.contract_number), ("Дата", comparison.contract_date))
    groups: dict[bool, tuple[list[str], list[Compared]]] = {}
    for label, field in fields:
        if field is None or field.kind == "equal":
            continue
        if not _belongs_to_header(field.left.evidence, left) or not _belongs_to_header(
            field.right.evidence, right
        ):
            continue
        series = field.kind == "missing_series_letter"
        manual = series or field.has_vlm_without_lines
        messages, sides = groups.setdefault(manual, ([], []))
        messages.append(
            "В номере договора может быть пропущена начальная буква серии."
            if series
            else f"{label} договора расходится между документами."
        )
        ordered = ((left, field.left), (right, field.right))
        if field.missing_series_on == "right":
            ordered = ordered[::-1]
        for header, sourced in ordered:
            sides.append(
                Compared(
                    label=f"{label} договора ({_HEADER_LABELS[header.kind]})",
                    value=str(sourced.value),
                    evidence=sourced.evidence,
                    entity_id=header.id,
                )
            )

    return [
        Finding(
            check_id=_CHECK_ID,
            message=" ".join(messages),
            confidence=1.0,
            compared=sides,
            bucket="manual" if manual else None,
        )
        for manual, (messages, sides) in sorted(groups.items())
    ]


def _belongs_to_header(evidence: Evidence | None, header: DocHeader) -> bool:
    """Проверяет принадлежность цитаты документу и диапазону страниц шапки.

    Args:
        evidence: Исходное основание реквизита.
        header: Шапка, из которой взят реквизит.

    Returns:
        Признак принадлежности основания шапке.
    """
    return (
        evidence is not None
        and evidence.doc_id == header.doc_id
        and header.page_from <= evidence.page <= header.page_to
    )


def _compare_headers(left: DocHeader, right: DocHeader) -> _HeaderComparison:
    """Сравнивает подтверждённые реквизиты договора двух шапок.

    Args:
        left: Первая шапка с нормализованными значениями договора.
        right: Вторая шапка с нормализованными значениями договора.

    Returns:
        Результат по каждому реквизиту в порядке переданных шапок. Для реквизита,
        который не подтверждён хотя бы с одной стороны, возвращается `None`.
    """
    return _HeaderComparison(
        contract_number=_compare_field(left.contract_number, right.contract_number, _series_side),
        contract_date=_compare_field(left.contract_date, right.contract_date),
    )


def _compare_field[T](
    left: Sourced[T], right: Sourced[T], detect_series: Callable[[T, T], _Side | None] | None = None
) -> _FieldComparison[T] | None:
    """Сохраняет пару полей, если оба значения подтверждены.

    Args:
        left: Исходное поле первой шапки.
        right: Исходное поле второй шапки.
        detect_series: Функция поиска стороны с пропущенной буквой серии номера.

    Returns:
        Сравнение исходных полей или `None`, если данных недостаточно.
    """
    if (
        left.status != "grounded"
        or right.status != "grounded"
        or left.value is None
        or right.value is None
        or left.evidence is None
        or right.evidence is None
    ):
        return None
    missing = detect_series(left.value, right.value) if detect_series is not None else None
    return _FieldComparison(left, right, missing_series_on=missing)


def _series_side(left: str, right: str) -> _Side | None:
    """Находит пропуск одной начальной буквы перед номером, начинающимся с цифры.

    Остальная часть номера, включая разделители и суффикс, должна совпасть целиком.

    Args:
        left: Нормализованный номер первой шапки.
        right: Нормализованный номер второй шапки.

    Returns:
        Сторону с коротким номером или `None`, если такое отличие не найдено.
    """
    shorter, longer, side = (
        (left, right, "left") if len(left) < len(right) else (right, left, "right")
    )
    if shorter[:1].isdecimal() and longer[1:] == shorter and longer[0].isalpha():
        return side
    return None
