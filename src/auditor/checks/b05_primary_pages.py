"""Проверяет размещение названной первички по страницам финансового отчёта."""

from auditor.checks import check
from auditor.checks.primary_data import (
    comparison,
    confirmed,
    owned_evidence,
    primary_targets,
    protect_vlm,
    same_requisites,
)
from auditor.config import RuleParams
from auditor.models import Compared, Finding, Kit, PrimaryDoc

_ID = "B05_primary_pages"


@check(id=_ID, type="B", needs=["fin_rows", "primary_docs", "links"])
def primary_pages(kit: Kit, _params: RuleParams) -> list[Finding]:
    """Сверяет подтверждённую страницу начала группы или охват диапазона.

    При неполном наборе связей проверяется только явное попадание
    титула или таблицы в диапазон в том же файле.
    При нескольких томах сквозная пагинация может отличаться от физической,
    поэтому обнаруженное расхождение передаётся на ручную сверку.
    """
    volumes = (
        {row.doc_id for row in kit.fin_rows}
        | {segment.doc_id for segment in kit.segments if segment.kind in {"fin_title", "fin_table"}}
        | {header.doc_id for header in kit.headers if header.kind == "fin_report"}
    )
    links = primary_targets(kit)
    docs = {doc.id: doc for doc in kit.primary_docs}
    findings = []
    for row in kit.fin_rows:
        source = confirmed(row.pages_raw, row)
        pages = set(row.pages)
        if not row.doc_refs or source is None or not pages or min(pages) < 1:
            continue
        matched = {}
        scores = []
        for ref in row.doc_refs:
            candidates = links.get(ref.id, {})
            if len(candidates) != 1:
                continue
            [(doc_id, link)] = candidates.items()
            doc = docs[doc_id]
            if link.method == "number" and same_requisites(ref, row, doc):
                matched[doc_id] = doc
                scores.append(link.score)
        if not matched:
            continue
        attachments = sorted(matched.values(), key=lambda doc: doc.id)
        different_file = any(doc.doc_id != row.doc_id for doc in attachments)
        single = len(pages) == 1 and (source.value or "").strip().isdecimal()
        if len(scores) != len(row.doc_refs):
            if single or different_file or not _overlaps_report(kit, row.doc_id, pages):
                continue
            reason = "Диапазон захватывает титул или финансовую таблицу."
        elif different_file:
            reason = "Номера страниц относятся к разным файлам ФО и первички."
        elif single:
            first = min(doc.page_from for doc in attachments)
            if first in pages:
                continue
            reason = f"Группа названных документов начинается на странице {first}."
        else:
            reason = _range_error(kit, row.doc_id, pages, attachments)
            if reason is None:
                continue
        sides = []
        for doc in attachments:
            evidence = owned_evidence(doc.evidence, doc)
            if evidence is None:
                break
            span = (
                str(doc.page_from)
                if doc.page_from == doc.page_to
                else f"{doc.page_from}–{doc.page_to}"
            )
            sides.append(
                Compared(
                    label="Страницы первичного документа",
                    value=span,
                    evidence=evidence,
                    entity_id=doc.id,
                )
            )
        if len(sides) != len(attachments):
            continue
        findings.append(
            protect_vlm(
                Finding(
                    check_id=_ID,
                    message=reason,
                    compared=[comparison("Страницы по финансовой таблице", source, row.id), *sides],
                    norm_key="ft_col_9_pages",
                    confidence=min(scores),
                    bucket="manual" if len(volumes) > 1 or different_file else None,
                )
            )
        )
    return findings


def _overlaps_report(kit: Kit, doc_id: str, pages: set[int]) -> bool:
    """Для проверки пересечения с титулом или таблицей не нужны все приложения."""
    return any(
        segment.page_from <= page <= segment.page_to
        for segment in kit.segments
        if segment.doc_id == doc_id and segment.kind in {"fin_title", "fin_table"}
        for page in pages
    )


def _range_error(
    kit: Kit, doc_id: str, pages: set[int], attachments: list[PrimaryDoc]
) -> str | None:
    """Проверяет границы приложений в пределах одного конкретного файла."""
    segments = [segment for segment in kit.segments if segment.doc_id == doc_id]
    if _overlaps_report(kit, doc_id, pages):
        return "Диапазон захватывает титул или финансовую таблицу."
    for doc in attachments:
        if (
            sum(doc.page_from <= page <= doc.page_to for page in pages)
            != doc.page_to - doc.page_from + 1
        ):
            return "Указанный диапазон не охватывает все страницы названных документов."
    ranges = [(doc.page_from, doc.page_to) for doc in kit.primary_docs if doc.doc_id == doc_id]
    ranges.extend((s.page_from, s.page_to) for s in segments if s.kind == "primary")
    if any(not any(start <= page <= end for start, end in ranges) for page in pages):
        return "Указанный диапазон выходит за пределы первичных документов."
    return None
