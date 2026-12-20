"""Сопоставляет ссылки из финансовой таблицы с документами первички."""

from collections import defaultdict
from datetime import date

from auditor.match._fields import canonical_number, grounded_value
from auditor.models import DocRef, FinTableRow, Kit, Link, PrimaryDoc, PrimaryKind


def link_primary_refs(kit: Kit) -> list[Link]:
    """Выбирает первичку того же вида для ссылок из финансовой таблицы.

    Args:
        kit: Комплект с финансовыми строками и документами первички.

    Returns:
        Связи в порядке ссылок таблицы. Ссылки без пары пропускаются.
    """
    by_kind: dict[PrimaryKind, list[PrimaryDoc]] = defaultdict(list)
    for document in kit.primary_docs:
        by_kind[document.kind].append(document)

    links = []
    for row in kit.fin_rows:
        for ref in row.doc_refs:
            if ref.kind is None:
                continue
            matched = _match_ref(row, ref, by_kind.get(ref.kind, []))
            if matched is not None:
                links.append(matched)
    return links


def _match_ref(row: FinTableRow, ref: DocRef, candidates: list[PrimaryDoc]) -> Link | None:
    """Выбирает единственного кандидата с наибольшим числом совпадений.

    Если в ссылке подтверждены номер и дата, должен совпасть хотя бы
    один из них. Полное совпадение имеет приоритет. При одном подтверждённом
    реквизите ссылки допустим только единственный документ нужного вида.
    При равенстве лучших кандидатов пары нет.

    Args:
        row: Строка финансовой таблицы, содержащая ссылку.
        ref: Ссылка из финансовой таблицы.
        candidates: Документы первички того же вида, что и ссылка.

    Returns:
        Связь с оценкой по доле совпавших реквизитов из двух или None,
        если подходящий документ не удалось однозначно определить.
    """
    number = canonical_number(ref.number, row)
    issued = grounded_value(ref.doc_date, row)
    if number is None and issued is None:
        return None
    has_both_fields = number is not None and issued is not None
    if not has_both_fields and len(candidates) != 1:
        return None

    ranked = [(_count_matches(number, issued, doc), doc.id) for doc in candidates]
    best = max((matches for matches, _ in ranked), default=0)
    if has_both_fields and best == 0:
        return None
    targets = [doc_id for matches, doc_id in ranked if matches == best]
    if len(targets) != 1:
        return None

    return Link(
        kind="docref_primary",
        left_id=ref.id,
        right_id=targets[0],
        method="number" if best == 2 else "partial",
        score=best / 2,
    )


def _count_matches(number: str | None, issued: date | None, document: PrimaryDoc) -> int:
    """Считает совпадения подтверждённых номера и даты с реквизитами первички.

    Args:
        number: Канонический номер из ссылки.
        issued: Дата из ссылки.
        document: Кандидат на связь.

    Returns:
        Число совпадений от нуля до двух.
    """
    same_number = number is not None and number == canonical_number(document.number, document)
    same_date = issued is not None and issued == grounded_value(document.doc_date, document)
    return int(same_number) + int(same_date)
