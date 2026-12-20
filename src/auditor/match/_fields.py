"""Читает подтверждённые поля исходных сущностей для сопоставления."""

from auditor.models import Entity, Sourced
from auditor.normalize import normalize_number


def grounded_value[T](field: Sourced[T], owner: Entity) -> T | None:
    """Достаёт значение поля, подтверждённое основанием в документе.

    Args:
        field: Поле строки или документа либо реквизит ссылки внутри строки.
        owner: Сущность, из которой извлечено поле.

    Returns:
        Значение, если цитата относится к документу и страницам своей сущности.
    """
    evidence = field.evidence
    if (
        field.status != "grounded"
        or evidence is None
        or evidence.doc_id != owner.doc_id
        or not owner.page_from <= evidence.page <= owner.page_to
    ):
        return None
    return field.value


def canonical_number(field: Sourced[str], owner: Entity) -> str | None:
    """Приводит подтверждённый номер к форме из нормализатора 3.3.

    Args:
        field: Поле номера.
        owner: Сущность, из которой извлечён номер.

    Returns:
        Канонический номер. Если нормализатор не может его выделить,
        реквизит считается недоступным.
    """
    value = grounded_value(field, owner)
    if value is None:
        return None
    try:
        return normalize_number(value)
    except ValueError:
        return None
