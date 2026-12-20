"""Сборка синтетических PDF и подставной движок OCR для тестов разбора (задачи 3.1, 3.2).

Кириллица набирается шрифтом Noto Sans из пакета `pymupdf-fonts`, как
в генераторе комплектов (`eval/gen/render.py`): встроенные шрифты PDF
кириллицы не содержат.
"""

import pymupdf

from auditor.ingest.ocr import RawLine

FONT_NAME = "F0"
FONT = pymupdf.Font("notos")


def new_page(doc: pymupdf.Document, width: float = 300, height: float = 200) -> pymupdf.Page:
    """Добавляет страницу с подключённым шрифтом Noto Sans."""
    page = doc.new_page(width=width, height=height)
    page.insert_font(fontname=FONT_NAME, fontbuffer=FONT.buffer)
    return page


def put(page: pymupdf.Page, x: float, y: float, text: str, size: float = 10) -> None:
    """Пишет текст от точки базовой линии (x, y)."""
    page.insert_text((x, y), text, fontname=FONT_NAME, fontsize=size)


def text_width(text: str, size: float = 10) -> float:
    """Ширина текста в пунктах при наборе шрифтом Noto Sans."""
    return FONT.text_length(text, size)


class FakeEngine:
    """Движок OCR с записанными ответами вместо PaddleOCR.

    `answers` сопоставляет размеру входного изображения (ширина, высота в пикселях)
    строки, которые движок «прочитал» на нём; на остальных изображениях он не видит
    ничего. `calls` хранит размеры всех изображений, которые ему передали.
    """

    def __init__(self) -> None:
        self.answers: dict[tuple[int, int], list[RawLine]] = {}
        self.calls: list[tuple[int, int]] = []

    def read(self, pix: pymupdf.Pixmap) -> list[RawLine]:
        size = (pix.width, pix.height)
        self.calls.append(size)
        return list(self.answers.get(size, []))
