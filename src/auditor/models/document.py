"""Разобранный документ: страницы, строки, слова, изображения и части файла.

Классы повторяют раздел 5 `docs/architecture.md`, подраздел «Разобранный
документ». Строки нумеруются сквозь весь документ; строки встроенных
изображений лежат только в `ImageRef.lines`. Пути `ImageRef.path`
и `Page.render_path` указывают на файлы в каталоге кеша.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from auditor.models.source import BBox

SegmentKind = Literal[
    "contract_body",
    "tz",
    "calculation",
    "regulation",
    "act",
    "upd",
    "invoice",
    "content_report",
    "fin_title",
    "fin_table",
    "primary",
    "act_form",
]
"""Назначение части файла; `act_form` это форма акта в приложении к договору."""

PrimaryKind = Literal[
    "payment_order",
    "invoice",
    "vat_invoice",
    "act",
    "timesheet",
    "labor_statement",
    "fx_rate",
    "letter",
    "offer",
    "other",
]
"""Вид документа первички."""


class Word(BaseModel):
    """Слово строки с рамкой."""

    text: str
    bbox: BBox


class Line(BaseModel):
    """Строка текста; `id` сквозной в пределах документа, модель видит его как `L017`."""

    id: int
    page: int
    text: str
    bbox: BBox
    channel: Literal["text", "ocr"]
    words: list[Word]


class ImageRef(BaseModel):
    """Встроенное изображение: `id` вида `img:<doc_id>:<n>`, вырезка, pHash и текст.

    Распознанный текст лежит в `lines` и в `Page.lines` не дублируется.
    """

    id: str
    page: int
    bbox: BBox
    path: Path
    phash: str
    lines: list[Line]


class Page(BaseModel):
    """Страница в пунктах после поворота.

    `readable` ложно, если на странице нет ни текстового слоя, ни распознанных строк.
    """

    number: int
    width: float
    height: float
    rotation: int
    render_dpi: int
    render_path: Path
    has_text_layer: bool
    readable: bool
    lines: list[Line]
    images: list[ImageRef]


class ParsedDocument(BaseModel):
    """Разобранный PDF; `doc_id` равен первым 8 знакам `sha256`."""

    doc_id: str
    path: Path
    sha256: str
    pages: list[Page]


class Segment(BaseModel):
    """Часть файла одного назначения; страницы с `page_from` по `page_to` включительно."""

    doc_id: str
    kind: SegmentKind
    primary_kind: PrimaryKind | None
    page_from: int
    page_to: int
