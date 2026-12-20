"""Вид документа по `doc_id`: по нему отчёт группирует замечания и разделы.

Вид берётся из шапки документа (`DocHeader.kind`), а если шапки нет,
из частей файла (`Segment.kind`). Порядок групп задаёт `common.group_order`
в настройках; виды, которых в нём нет, идут после.
"""

from collections.abc import Sequence

from auditor.models import Kit

KIND_LABEL = {
    "act": "акт",
    "upd": "УПД",
    "invoice": "счёт",
    "content_report": "содержательный отчёт",
    "fin_report": "финансовый отчёт",
    "contract": "договор",
    "other": "другой документ",
}
"""Подпись вида документа на странице."""

SEGMENT_KIND = {
    "act": "act",
    "upd": "upd",
    "invoice": "invoice",
    "content_report": "content_report",
    "fin_title": "fin_report",
    "fin_table": "fin_report",
    "primary": "fin_report",
    "contract_body": "contract",
    "tz": "contract",
    "calculation": "contract",
    "act_form": "contract",
    "regulation": "contract",
}
"""Вид документа по назначению части файла."""


def document_kinds(kit: Kit) -> dict[str, str]:
    """Определяет вид каждого документа комплекта.

    Args:
        kit: Комплект.

    Returns:
        Вид по `doc_id`; документ без шапки и частей получает вид `other`.
    """
    kinds: dict[str, str] = {}
    for header in kit.headers:
        kinds.setdefault(header.doc_id, header.kind)
    for segment in kit.segments:
        kinds.setdefault(segment.doc_id, SEGMENT_KIND.get(segment.kind, "other"))
    for doc in kit.documents:
        kinds.setdefault(doc.doc_id, "other")
    return kinds


def kind_rank(kind: str, group_order: Sequence[str]) -> int:
    """Возвращает место вида документа в порядке групп.

    Args:
        kind: Вид документа.
        group_order: Порядок из `common.group_order`.

    Returns:
        Индекс вида в порядке или длину порядка, если вида в нём нет.
    """
    return group_order.index(kind) if kind in group_order else len(group_order)
