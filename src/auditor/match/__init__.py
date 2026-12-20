"""Стадия 4: сопоставление строк калькуляции, акта, финансовой таблицы и первички."""

from auditor.match.payments import link_payments
from auditor.match.primary import link_primary_refs
from auditor.match.rows import link_rows
from auditor.match.sections import link_sections
from auditor.models import Kit, Link

_REVIEW_LEXICAL_THRESHOLD = 90
"""Стартовое значение для этапа 2 до согласования настройки в rules.yaml."""


def link(kit: Kit) -> list[Link]:
    """Строит связи для извлечённых сущностей комплекта.

    Args:
        kit: Комплект с результатами извлечения.

    Returns:
        Новые связи, которые конвейер записывает в комплект.
    """
    return [
        *link_rows(kit, lexical_threshold=_REVIEW_LEXICAL_THRESHOLD),
        *link_primary_refs(kit),
        *link_payments(kit),
        *link_sections(kit, lexical_threshold=_REVIEW_LEXICAL_THRESHOLD),
    ]
