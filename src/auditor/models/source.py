"""Источник значения: рамка, период, основание и извлечённое значение с происхождением.

Классы повторяют раздел 5 `docs/architecture.md`, подраздел «Источник и значение».
Имена и типы полей менять нельзя: на них опираются все стадии.
"""

import hashlib
from collections.abc import Iterable
from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, model_validator


class BBox(BaseModel):
    """Рамка в пунктах PDF на странице после поворота; начало координат слева сверху."""

    x0: float
    y0: float
    x1: float
    y1: float


class DateRange(BaseModel):
    """Период с первого по последний день включительно."""

    start: date
    end: date


class Evidence(BaseModel):
    """Место в документе, на которое можно сослаться.

    Цитата `quote` записывается дословно, как в источнике. При каналах `ocr`
    и `vlm` рамка обязательна: без неё отчёт не покажет, где на картинке
    прочитано значение. У канала `vlm` рамкой служат строки OCR или рамка
    всего изображения.
    """

    doc_id: str
    page: int
    quote: str
    bbox: BBox | None = None
    channel: Literal["text", "ocr", "vlm"]
    line_ids: list[int] = []

    @model_validator(mode="after")
    def _bbox_for_images(self) -> Self:
        """Отклоняет основание с картинки без рамки.

        Returns:
            То же основание.

        Raises:
            ValueError: Канал `ocr` или `vlm`, а рамки нет.
        """
        if self.channel in ("ocr", "vlm") and self.bbox is None:
            raise ValueError(f"основанию канала {self.channel} нужна рамка bbox")
        return self


class Sourced[T](BaseModel):
    """Извлечённое значение с происхождением.

    Инвариант по статусу:

    - `grounded`: цитата найдена, `value` и `evidence` заполнены;
    - `ungrounded`: модель вернула значение, но цитата не найдена; `raw` заполнен,
      `evidence` пуст, `value` может быть заполнен;
    - `absent`: модель не нашла значения в прочитанном тексте; `value`, `raw`
      и `evidence` пусты.

    Проверки сравнивают только `grounded`.
    """

    value: T | None
    raw: str | None
    evidence: Evidence | None
    status: Literal["grounded", "ungrounded", "absent"]

    @model_validator(mode="after")
    def _status_invariant(self) -> Self:
        """Отклоняет значение, поля которого не согласуются со статусом.

        Returns:
            То же значение.

        Raises:
            ValueError: Нарушен инвариант статуса из описания класса.
        """
        if self.status == "grounded" and (self.value is None or self.evidence is None):
            raise ValueError("grounded: нужны value и evidence")
        if self.status == "ungrounded" and (self.raw is None or self.evidence is not None):
            raise ValueError("ungrounded: нужен raw, evidence должен быть пуст")
        if self.status == "absent" and not (
            self.value is None and self.raw is None and self.evidence is None
        ):
            raise ValueError("absent: value, raw и evidence должны быть пусты")
        return self


def doc_id_for(data: bytes) -> str:
    """Строит идентификатор документа по соглашению раздела 5 архитектуры.

    Args:
        data: Байты файла документа.

    Returns:
        Первые 8 знаков sha256 файла.
    """
    return hashlib.sha256(data).hexdigest()[:8]


def kit_id_for(doc_ids: Iterable[str]) -> str:
    """Строит идентификатор комплекта по соглашению раздела 5 архитектуры.

    Идентификаторы документов сортируются и склеиваются без разделителя:
    у них одинаковая длина, поэтому склейка однозначна.

    Args:
        doc_ids: Идентификаторы документов комплекта в любом порядке.

    Returns:
        Первые 8 знаков sha256 от склеенных отсортированных идентификаторов.
    """
    return hashlib.sha256("".join(sorted(doc_ids)).encode()).hexdigest()[:8]
