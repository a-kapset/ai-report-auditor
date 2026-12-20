"""Проверяет реквизиты ссылки ФО и наличие ссылок на приложенную первичку."""

from datetime import date
from typing import Literal

from auditor.checks import check
from auditor.checks.primary_data import (
    comparison,
    confirmed,
    field_number,
    incomplete_primary,
    missing_side,
    number_key,
    primary_area,
    primary_side,
    primary_targets,
    protect_vlm,
)
from auditor.config import RuleParams
from auditor.models import Compared, DocRef, Finding, FinTableRow, Kit, PrimaryDoc, Sourced

_ID = "B04_primary_refs"
_SUPPORTING = {"fx_rate", "letter", "other"}
type _Severity = Literal["high", "medium", "low"]


@check(id=_ID, type="B", needs=["fin_rows"], optional=["primary_docs", "links"])
def primary_references(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет подтверждённые ссылки и отмечает неполный поиск вручную."""
    severity = _missing_severity(params)
    by_ref = primary_targets(kit)
    proof = {doc.id: doc for doc in kit.primary_docs}
    mentioned: set[str] = set()
    seen: set[tuple[object, ...]] = set()
    findings: list[Finding] = []
    for row in sorted(kit.fin_rows, key=lambda row: row.id):
        for ref in row.doc_refs:
            number, issued = confirmed(ref.number, row), confirmed(ref.doc_date, row)
            same_kind = [doc for doc in kit.primary_docs if doc.kind == ref.kind]
            if ref.kind is None or (number is None and issued is None):
                # Неясная ссылка не доказывает, что возможное приложение не упомянуто.
                mentioned.update(doc.id for doc in same_kind)
                continue
            candidates = by_ref.get(ref.id, {})
            mentioned.update(doc.id for doc in same_kind if _compatible(row, ref, doc))
            key = (
                ref.kind,
                number.value if number else None,
                issued.value if issued else None,
                *sorted(candidates),
            )
            if key in seen:
                continue
            seen.add(key)
            # У старого сопоставления единственный чужой документ мог получить
            # partial с оценкой 0. Отсутствие доказывают реквизиты, а не score.
            if (
                same_kind
                and all(_both_differ(row, ref, doc) for doc in same_kind)
                and not incomplete_primary(kit)
            ):
                findings.append(protect_vlm(_missing(kit, _ref_side(row, ref), severity)))
                continue
            mentioned.update(candidates)
            if len(candidates) == 1:
                [(doc_id, link)] = candidates.items()
                finding = _linked(row, ref, proof[doc_id], link.score, link.method == "partial")
            else:
                finding = _unmatched(kit, row, ref, same_kind, severity)
                if finding is not None and not candidates and len(same_kind) == 1:
                    mentioned.add(same_kind[0].id)
            if finding is not None:
                findings.append(protect_vlm(finding))
    for doc in sorted(kit.primary_docs, key=lambda doc: doc.id):
        if doc.id not in mentioned and doc.kind not in _SUPPORTING and (side := primary_side(doc)):
            findings.append(
                Finding(
                    check_id=_ID,
                    message="Приложенный документ не упомянут в финансовой таблице.",
                    compared=[side, missing_side("Ссылка в финансовой таблице")],
                    confidence=1,
                    bucket="manual",
                )
            )
    return findings


def _missing_severity(params: RuleParams) -> _Severity:
    """Читает шкалу ненайденного документа отдельно от критичности B04."""
    value = params.get("severity_not_found", "high")
    match value:
        case "high" | "medium" | "low":
            return value
        case _:
            raise ValueError(f"{_ID}: severity_not_found задаётся как high, medium или low")


def _compatible(row: FinTableRow, ref: DocRef, doc: PrimaryDoc) -> bool:
    """Проверяет возможную пару для ручной оценки, не создавая Link."""
    number, other = field_number(ref.number, row), field_number(doc.number, doc)
    issued, doc_date = confirmed(ref.doc_date, row), confirmed(doc.doc_date, doc)
    return (number is not None and number == other) or (
        issued is not None and doc_date is not None and issued.value == doc_date.value
    )


def _both_differ(row: FinTableRow, ref: DocRef, doc: PrimaryDoc) -> bool:
    """Оба реквизита должны быть подтверждены на обеих сторонах и различаться."""
    number, other = field_number(ref.number, row), field_number(doc.number, doc)
    issued, doc_date = confirmed(ref.doc_date, row), confirmed(doc.doc_date, doc)
    return (
        number is not None
        and other is not None
        and number != other
        and issued is not None
        and doc_date is not None
        and issued.value != doc_date.value
    )


def _ref_side(row: FinTableRow, ref: DocRef) -> list[Compared]:
    """Сохраняет цитату реквизита, не повторяя одну строку сразу двумя сторонами."""
    if number := confirmed(ref.number, row):
        return [comparison("Ссылка ФО, номер", number, ref.id)]
    if issued := confirmed(ref.doc_date, row):
        return [comparison("Ссылка ФО, дата", issued, ref.id)]
    return []


def _unmatched(
    kit: Kit, row: FinTableRow, ref: DocRef, same_kind: list[PrimaryDoc], severity: _Severity
) -> Finding | None:
    """Различает доказанное отсутствие документа и неопределённый результат поиска."""
    sides = _ref_side(row, ref)
    if not sides:
        return None
    compatible = [doc for doc in same_kind if _compatible(row, ref, doc)]
    incomplete = incomplete_primary(kit)
    if len(compatible) == 1 and not incomplete:
        # Единственный возможный документ без связи не доказывает дефекта.
        return None
    if (
        same_kind
        or incomplete
        or any(
            link.kind == "docref_primary" and link.left_id == ref.id and link.right_id is not None
            for link in kit.links
        )
    ):
        details = "неполное чтение первички" if incomplete else "связь не подтверждена однозначно"
        review_docs = same_kind if len(same_kind) == 1 else compatible
        evidence = [
            side
            for doc in sorted(review_docs, key=lambda doc: doc.id)
            if (side := primary_side(doc)) is not None
        ]
        return Finding(
            check_id=_ID,
            message=f"Проверьте документ, названный в ФО ({details}).",
            compared=[*sides, *(evidence or [missing_side(primary_area(kit))])],
            confidence=1,
            bucket="manual",
        )
    return _missing(kit, sides, severity)


def _missing(kit: Kit, sides: list[Compared], severity: _Severity) -> Finding:
    """Формирует запись о документе, не найденном при полном поиске."""
    return Finding(
        check_id=_ID,
        message="Первичный документ, названный в ФО, не найден.",
        compared=[*sides, missing_side(primary_area(kit))],
        confidence=1,
        severity=severity,
        norm_key="ft_col_6_docs",
    )


def _linked(
    row: FinTableRow, ref: DocRef, doc: PrimaryDoc, score: float, partial: bool
) -> Finding | None:
    """Показывает только доказанные отличия для выбранного документа.

    Одинаковые канонические номера не создают запись. Различие
    подтверждённых дат проверяется независимо от написания номера.
    """
    mismatches: list[Compared] = []
    number, other = confirmed(ref.number, row), confirmed(doc.number, doc)
    issued, doc_date = confirmed(ref.doc_date, row), confirmed(doc.doc_date, doc)
    if number is not None and other is not None:
        left, right = _written(number), _written(other)
        left_key, right_key = number_key(number.value), number_key(other.value)
        if left_key is not None and right_key is not None and left_key != right_key:
            sides = [
                Compared(
                    label="Ссылка ФО, номер", value=left, evidence=number.evidence, entity_id=ref.id
                ),
                Compared(
                    label="Первичный документ, номер",
                    value=right,
                    evidence=other.evidence,
                    entity_id=doc.id,
                ),
            ]
            mismatches.extend(sides)
    if issued and doc_date and issued.value != doc_date.value:
        mismatches.extend(_date_sides(issued, doc_date, ref, doc))
    if mismatches:
        return Finding(
            check_id=_ID,
            message="Реквизиты ссылки ФО и первичного документа отличаются.",
            compared=mismatches,
            confidence=score,
        )
    if partial and (number is None or other is None or issued is None or doc_date is None):
        sides = _ref_side(row, ref)
        if sides:
            return Finding(
                check_id=_ID,
                message="Реквизиты связи подтверждены не полностью.",
                compared=[*sides, primary_side(doc) or missing_side("Реквизиты документа")],
                confidence=score,
                bucket="manual",
            )
    return None


def _written(number: Sourced[str]) -> str:
    """Сохраняет написание подтверждённого номера, опуская заголовок документа."""
    raw = (number.raw or "").strip()
    key = number_key(number.value)
    _, sign, suffix = raw.rpartition("№")
    if sign and key is not None and number_key(suffix) == key:
        return suffix.strip()
    if key is not None and number_key(raw) == key:
        return raw
    return number.value or ""


def _date_sides(
    issued: Sourced[date], doc_date: Sourced[date], ref: DocRef, doc: PrimaryDoc
) -> list[Compared]:
    """Сохраняет основания дат на обеих сторонах."""
    return [
        comparison("Ссылка ФО, дата", issued, ref.id),
        comparison("Первичный документ, дата", doc_date, doc.id),
    ]
