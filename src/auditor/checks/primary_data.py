"""Общие основания и связи для проверок первичных документов."""

from auditor.models import (
    Compared,
    DocRef,
    Entity,
    Evidence,
    Finding,
    Kit,
    Link,
    PrimaryDoc,
    Sourced,
)
from auditor.normalize import normalize_number


def owned_evidence(evidence: Evidence | None, owner: Entity) -> Evidence | None:
    """Возвращает непустую цитату документа и страниц указанной сущности."""
    if (
        evidence is not None
        and evidence.doc_id == owner.doc_id
        and owner.page_from <= evidence.page <= owner.page_to
        and evidence.quote.strip()
    ):
        return evidence
    return None


def confirmed[T](source: Sourced[T], owner: Entity) -> Sourced[T] | None:
    """Берёт только значение со статусом grounded и собственным основанием."""
    if (
        source.status == "grounded"
        and source.value is not None
        and owned_evidence(source.evidence, owner) is not None
    ):
        return source
    return None


def number_key(value: str | None) -> str | None:
    """Сравнивает номера по словарю нормализатора, сохраняя значащую пунктуацию."""
    if value and value.strip():
        try:
            return normalize_number(value)
        except ValueError:
            return None
    return None


def field_number(source: Sourced[str], owner: Entity) -> str | None:
    """Возвращает ключ подтверждённого номера."""
    value = confirmed(source, owner)
    return number_key(value.value) if value is not None else None


def same_requisites(ref: DocRef, owner: Entity, doc: PrimaryDoc) -> bool:
    """Проверяет, что все подтверждённые реквизиты ссылки совпадают с документом."""
    if ref.kind != doc.kind:
        return False
    number = field_number(ref.number, owner)
    issued = confirmed(ref.doc_date, owner)
    if number is None and (issued is None or ref.number.status != "absent"):
        return False
    if number is not None and number != field_number(doc.number, doc):
        return False
    if issued is None:
        return number is not None and ref.doc_date.status == "absent"
    other = confirmed(doc.doc_date, doc)
    return other is not None and issued.value == other.value


def comparison[T](label: str, field: Sourced[T], entity_id: str) -> Compared:
    """Записывает подтверждённое поле без изменения его основания."""
    return Compared(
        label=label, value=str(field.value), evidence=field.evidence, entity_id=entity_id
    )


def primary_side(doc: PrimaryDoc) -> Compared | None:
    """Даёт основание приложенного документа по номеру, дате или заголовку."""
    if number := confirmed(doc.number, doc):
        return comparison("Первичный документ, номер", number, doc.id)
    if issued := confirmed(doc.doc_date, doc):
        return comparison("Первичный документ, дата", issued, doc.id)
    if evidence := owned_evidence(doc.evidence, doc):
        return Compared(
            label="Первичный документ", value=evidence.quote, evidence=evidence, entity_id=doc.id
        )
    return None


def primary_targets(kit: Kit) -> dict[str, dict[str, Link]]:
    """Индексирует направленные ссылки ФО по ID, схлопывая повтор связи с документом."""
    refs = {ref.id: ref.kind for row in kit.fin_rows for ref in row.doc_refs}
    docs = {doc.id: doc for doc in kit.primary_docs}
    result: dict[str, dict[str, Link]] = {}
    for link in kit.links:
        if link.kind != "docref_primary" or link.right_id is None:
            continue
        doc = docs.get(link.right_id)
        if (
            doc is None
            or refs.get(link.left_id) != doc.kind
            or link.method not in {"number", "partial"}
        ):
            continue
        candidates = result.setdefault(link.left_id, {})
        previous = candidates.get(doc.id)
        rank = (link.method == "number", link.score)
        if previous is None or rank > (previous.method == "number", previous.score):
            candidates[doc.id] = link
    return result


def incomplete_primary(kit: Kit) -> bool:
    """Проверяет полноту чтения по страницам и сегментам области первички.

    Если первичка не выделена сегментами, непрочитанная страница вне
    классифицированных частей могла содержать искомый документ.
    """
    primary_segments = [segment for segment in kit.segments if segment.kind == "primary"]
    if any(doc.kind == "other" for doc in kit.primary_docs):
        return True
    pages = {(doc.doc_id, page.number): page for doc in kit.documents for page in doc.pages}
    for segment in primary_segments:
        segment_pages = [
            page
            for (doc_id, number), page in pages.items()
            if doc_id == segment.doc_id and segment.page_from <= number <= segment.page_to
        ]
        if len(segment_pages) != segment.page_to - segment.page_from + 1 or any(
            not page.readable for page in segment_pages
        ):
            return True
        if segment.primary_kind in {None, "other"} or not any(
            doc.doc_id == segment.doc_id
            and doc.kind == segment.primary_kind
            and doc.page_from <= segment.page_from <= segment.page_to <= doc.page_to
            for doc in kit.primary_docs
        ):
            return True
    return any(
        not page.readable
        and not any(
            segment.doc_id == doc_id and segment.page_from <= number <= segment.page_to
            for segment in kit.segments
        )
        for (doc_id, number), page in pages.items()
    )


def missing_side(label: str) -> Compared:
    """Описывает область поиска при отсутствии второго источника."""
    return Compared(label=label, value=None, evidence=None)


def protect_vlm(finding: Finding) -> Finding:
    """Отправляет основание VLM без распознанных строк на ручную проверку."""
    if any(
        side.evidence and side.evidence.channel == "vlm" and not side.evidence.line_ids
        for side in finding.compared
    ):
        return finding.model_copy(update={"bucket": "manual"})
    return finding


def primary_area(kit: Kit) -> str:
    """Называет область, в которой проверено наличие первичных документов."""
    ids = {doc.doc_id for doc in kit.primary_docs} | {
        segment.doc_id for segment in kit.segments if segment.kind == "primary"
    }
    return "приложения комплекта" if len(ids) != 1 else f"первичка документа {next(iter(ids))}"
