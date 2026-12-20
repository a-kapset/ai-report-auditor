"""Сверяет названные периоды и дату счёта исполнителя."""

from collections.abc import Iterable
from datetime import date

from auditor.checks import check
from auditor.checks.period_data import (
    confirmed,
    confirmed_period,
    purpose_month,
    range_text,
    reporting_period,
)
from auditor.config import RuleParams
from auditor.models import Compared, DateRange, Entity, Finding, Kit, Sourced

_ID = "C01_periods"


@check(
    id=_ID,
    type="C",
    needs=["period"],
    optional=["act", "upd", "invoice", "content_report", "fin_report", "sections", "primary_docs"],
)
def periods(kit: Kit, _params: RuleParams) -> list[Finding]:
    """Сравнивает даты и периоды по их смыслу и подтверждённым источникам."""
    report = reporting_period(kit)
    if report is None:
        return []
    result = []
    for header in sorted(kit.headers, key=lambda header: header.id):
        result.extend(
            _period_findings([header.period], header, "Отчётный период в шапке", report, exact=True)
        )
        if header.kind in {"act", "upd"}:
            result.extend(
                _period_findings([header.fact_period], header, "Фактический срок услуг", report)
            )
        if header.kind == "invoice":
            issued = confirmed(header.doc_date, header)
            if issued is not None and issued[0] < report[0].end:
                day, evidence = issued
                first = Compared(
                    label="Дата счёта исполнителя",
                    value=f"{day:%d.%m.%Y}",
                    evidence=evidence,
                    entity_id=header.id,
                )
                result.append(
                    _finding(
                        "Дата счёта исполнителя раньше окончания отчётного периода.",
                        first,
                        report[1],
                    )
                )
    for section in sorted(kit.sections, key=lambda section: section.id):
        result.extend(
            _period_findings(section.period_mentions, section, "Период в разделе СО", report)
        )
    for item in sorted(kit.primary_docs, key=lambda item: item.id):
        named = purpose_month(item, report[0])
        if named is not None and not named[0]:
            result.append(
                _finding(
                    "Месяц в назначении платежа отличается от отчётного месяца.",
                    named[1],
                    report[1],
                    manual=True,
                )
            )
        timesheet = item.kind == "timesheet"
        result.extend(
            _period_findings(
                item.periods,
                item,
                "Период табеля" if timesheet else "Период первичного документа",
                report,
                exact=timesheet,
                manual=not timesheet,
                overlap_is_manual=not timesheet,
            )
        )
    return result


def _period_findings(
    fields: Iterable[Sourced[DateRange]],
    owner: Entity,
    label: str,
    report: tuple[DateRange, Compared],
    *,
    exact: bool = False,
    manual: bool = False,
    overlap_is_manual: bool = True,
) -> Iterable[Finding]:
    """Сверяет каждый подтверждённый интервал, устраняя повторы внутри сущности.

    Срок услуг и упоминания внутри периода допустимы. Для отчётной шапки
    и табеля сверяются обе границы. Частичное пересечение требует ручной
    сверки, кроме табеля, для которого требуется точное совпадение.
    """
    window, reference = report
    sources = [source for field in fields if (source := confirmed_period(field, owner)) is not None]
    sources.sort(
        key=lambda source: (
            source[0].start,
            source[0].end,
            source[1].page,
            min(source[1].line_ids, default=0),
            source[1].quote,
        )
    )
    seen: set[tuple[date, date]] = set()
    for value, evidence in sources:
        key = (value.start, value.end)
        if key in seen:
            continue
        seen.add(key)
        if value == window or (
            not exact and window.start <= value.start <= value.end <= window.end
        ):
            continue
        overlap = value.start <= window.end and window.start <= value.end
        side = Compared(label=label, value=range_text(value), evidence=evidence, entity_id=owner.id)
        yield _finding(
            f"{label} отличается от периода комплекта.",
            side,
            reference,
            manual=manual or (overlap and overlap_is_manual),
        )


def _finding(
    message: str, first: Compared, reference: Compared, *, manual: bool = False
) -> Finding:
    """Сохраняет обе цитаты и отправляет VLM без строк на ручную проверку."""
    sides = [first, reference]
    vlm = any(
        side.evidence is not None and side.evidence.channel == "vlm" and not side.evidence.line_ids
        for side in sides
    )
    return Finding(
        check_id=_ID,
        message=message,
        compared=sides,
        confidence=1,
        bucket="manual" if manual or vlm else None,
    )
