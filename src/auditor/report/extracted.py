"""Страница `extracted.html`: что извлечено из каждого документа комплекта.

Страница нужна для критерия «корректность извлечения» и для отладки
(раздел 7 архитектуры). Для каждого документа перечислены части файла
и все сущности, взятые из него: у каждого поля значение, запись в документе,
статус, цитата основания и страница. Значения без подтверждённой цитаты
(`ungrounded`) и ненайденные (`absent`) выделены. Сверху сведения
о комплекте: период, редакция регламента, срок мероприятия, число связей.

Страница открывается без сети, текст экранируется шаблоном Jinja2.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from jinja2 import Environment, PackageLoader
from pydantic import BaseModel

from auditor.config import Rules
from auditor.models import DateRange, Entity, Evidence, Kit, Sourced
from auditor.report.kinds import KIND_LABEL, document_kinds, kind_rank

STATUS = {"grounded": "подтверждено", "ungrounded": "без цитаты", "absent": "не найдено"}
EDITION = {"old": "старая редакция", "new": "новая редакция"}
ENTITIES = (
    ("headers", "Шапки и итоги"),
    ("work_items", "Строки калькуляции"),
    ("act_rows", "Строки акта или УПД"),
    ("fin_rows", "Строки финансовой таблицы"),
    ("primary_docs", "Первичка"),
    ("labor_statements", "Бухгалтерские справки"),
    ("sections", "Разделы содержательного отчёта"),
    ("figures", "Изображения"),
)
"""Списки сущностей `Kit` в порядке вывода и их заголовки."""

SKIP = {"id", "doc_id", "page_from", "page_to", "evidence"}
"""Поля сущности, которые показаны в её заголовке, а не строками таблицы."""


@dataclass(frozen=True)
class FieldView:
    """Одно поле сущности: `status` пуст у полей, которые не извлекаются из текста."""

    name: str
    value: str
    raw: str
    status: str
    status_label: str
    quote: str
    page: str


@dataclass(frozen=True)
class EntityView:
    """Сущность с её полями."""

    id: str
    pages: str
    fields: list[FieldView]


@dataclass(frozen=True)
class DocumentView:
    """Документ комплекта: части файла, сущности по спискам и счёт статусов."""

    doc_id: str
    file: str
    kind: str
    pages: int
    unreadable: int
    segments: list[str]
    groups: list[tuple[str, list[EntityView]]]
    counts: dict[str, int]


def write_extracted_html(kit: Kit, path: Path, rules: Rules) -> None:
    """Пишет страницу извлечённого.

    Args:
        kit: Комплект.
        path: Путь к `extracted.html`.
        rules: Настройки; порядок документов берётся из `common.group_order`.
    """
    kinds = document_kinds(kit)
    order = rules.common.group_order
    documents = sorted(
        kit.documents, key=lambda doc: (kind_rank(kinds[doc.doc_id], order), doc.path.name)
    )
    views = [_document_view(kit, doc.doc_id, kinds) for doc in documents]
    meta = kit.meta
    environment = Environment(loader=PackageLoader("auditor.report", "templates"), autoescape=True)
    html = environment.get_template("extracted.html.j2").render(
        kit_id=kit.kit_id,
        period=list(_walk(meta.period, "period")),
        edition=EDITION.get(meta.regulation_edition or "", "не определена"),
        event_window=list(_walk(meta.event_window, "event_window")) if meta.event_window else [],
        links=len(kit.links),
        documents=views,
    )
    path.write_text(html, encoding="utf-8")


def _document_view(kit: Kit, doc_id: str, kinds: dict[str, str]) -> DocumentView:
    """Собирает всё, что извлечено из одного документа.

    Args:
        kit: Комплект.
        doc_id: Документ.
        kinds: Виды документов по `doc_id`.

    Returns:
        Документ с частями файла, сущностями и числом значений каждого статуса.
    """
    doc = next(d for d in kit.documents if d.doc_id == doc_id)
    groups = []
    counts = dict.fromkeys(STATUS, 0)
    for attribute, title in ENTITIES:
        entities: list[Entity] = [e for e in getattr(kit, attribute) if e.doc_id == doc_id]
        views = []
        for entity in entities:
            fields = [
                field
                for name in type(entity).model_fields
                if name not in SKIP
                for field in _walk(getattr(entity, name), name)
            ]
            for field in fields:
                if field.status:
                    counts[field.status] += 1
            pages = (
                f"{entity.page_from}"
                if entity.page_from == entity.page_to
                else (f"{entity.page_from}–{entity.page_to}")
            )
            views.append(EntityView(id=entity.id, pages=pages, fields=fields))
        if views:
            groups.append((title, views))
    segments = [
        f"{segment.kind}{' (' + segment.primary_kind + ')' if segment.primary_kind else ''}, "
        f"с. {segment.page_from}–{segment.page_to}"
        for segment in kit.segments
        if segment.doc_id == doc_id
    ]
    return DocumentView(
        doc_id=doc_id,
        file=doc.path.name,
        kind=KIND_LABEL[kinds[doc_id]],
        pages=len(doc.pages),
        unreadable=sum(1 for page in doc.pages if not page.readable),
        segments=segments,
        groups=groups,
        counts=counts,
    )


def _walk(value: object, name: str) -> Iterator[FieldView]:
    """Раскладывает значение поля на строки таблицы.

    `Sourced` даёт одну строку со статусом и цитатой, вложенная модель и список
    раскладываются по своим полям с путём вида `doc_refs[0].number`.

    Args:
        value: Значение поля.
        name: Путь поля.

    Yields:
        Строки таблицы.
    """
    if isinstance(value, Sourced):
        evidence = value.evidence
        yield FieldView(
            name=name,
            value=_display(value.value),
            raw=value.raw or "",
            status=value.status,
            status_label=STATUS[value.status],
            quote=evidence.quote if evidence else "",
            page=str(evidence.page) if evidence else "",
        )
    elif isinstance(value, Evidence):
        yield FieldView(name, value.quote, "", "", "", value.quote, str(value.page))
    elif isinstance(value, DateRange):
        yield FieldView(name, _display(value), "", "", "", "", "")
    elif isinstance(value, BaseModel):
        for field in type(value).model_fields:
            yield from _walk(getattr(value, field), f"{name}.{field}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, f"{name}[{index}]")
    else:
        yield FieldView(name, _display(value), "", "", "", "", "")


def _display(value: object) -> str:
    """Записывает значение для таблицы.

    Args:
        value: Нормализованное значение.

    Returns:
        Дата как «01.10.2026», период через «–», сумма без экспоненты, `None` как пустая строка.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, Decimal):
        return f"{value:f}"
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, DateRange):
        return f"{_display(value.start)}–{_display(value.end)}"
    return str(value)
