"""Сборка PDF из HTML средствами PyMuPDF.

Текст набирается шрифтом Noto Sans из пакета `pymupdf-fonts`: встроенные
шрифты PDF не содержат кириллицы. Таблицы рисуются с рамками ячеек, поэтому
`page.find_tables()` извлекает их по ячейкам, как таблицы настоящих документов
с текстовым слоем. Сохранённые байты не зависят от времени сборки: в метаданных
нет дат, идентификатор файла не генерируется заново.
"""

import io
import random
from collections.abc import Mapping, Sequence
from pathlib import Path

import pymupdf

GENERATOR = "eval.gen"
"""Значение полей `creator` и `producer` в метаданных собранных PDF."""

PAGE = pymupdf.paper_rect("a4")
MARGIN = 50

CSS = """
body { font-family: sans-serif; font-size: 10pt; }
h1 { font-size: 13pt; font-weight: bold; text-align: center; margin: 4pt 0; }
h2 { font-size: 11pt; font-weight: bold; margin: 8pt 0 3pt 0; }
p { margin: 3pt 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; }
th, td { border: 0.5pt solid black; padding: 3pt; vertical-align: top; }
th { font-weight: bold; }
.wide { font-size: 7.5pt; }
.num { white-space: nowrap; }
.center { text-align: center; }
.right { text-align: right; }
.caption { font-size: 9pt; text-align: center; }
"""


def html_to_pdf(html: str, images: Mapping[str, bytes] | None = None) -> pymupdf.Document:
    """Набирает HTML на страницах A4 с полями.

    Args:
        html: Тело документа. Поддерживается подмножество HTML и CSS движка Story.
        images: PNG по именам файлов, на которые ссылаются теги `<img src=...>`.

    Returns:
        Открытый документ; столько страниц, сколько понадобилось тексту.
    """
    archive = pymupdf.Archive()
    css = pymupdf.css_for_pymupdf_font("notos", archive=archive, name="sans-serif")
    css = pymupdf.css_for_pymupdf_font("notosbo", CSS=css, archive=archive, name="sans-serif")
    for name, data in (images or {}).items():
        archive.add(data, name)
    story = pymupdf.Story(html=html, user_css=css + CSS, archive=archive)
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    area = PAGE + (MARGIN, MARGIN, -MARGIN, -MARGIN)
    more = True
    while more:
        device = writer.begin_page(PAGE)
        more, _ = story.place(area)
        story.draw(device)
        writer.end_page()
    writer.close()
    return pymupdf.open("pdf", buffer.getvalue())


def join(parts: Sequence[pymupdf.Document]) -> pymupdf.Document:
    """Склеивает части в один документ; каждая часть начинается с новой страницы.

    Args:
        parts: Документы в нужном порядке.

    Returns:
        Новый документ со страницами всех частей.
    """
    doc = pymupdf.open()
    for part in parts:
        doc.insert_pdf(part)
    return doc


def save(doc: pymupdf.Document, path: Path, title: str) -> None:
    """Сохраняет документ так, чтобы повторная сборка давала те же байты.

    Шрифты урезаются до использованных знаков: без этого каждый файл
    несёт шрифт целиком и весит около полумегабайта.

    Args:
        doc: Собранный документ.
        path: Куда записать PDF.
        title: Название документа для метаданных.
    """
    doc.subset_fonts()
    doc.set_metadata(
        {
            "title": title,
            "author": "",
            "subject": "",
            "keywords": "",
            "creator": GENERATOR,
            "producer": GENERATOR,
            "creationDate": "",
            "modDate": "",
        }
    )
    path.write_bytes(doc.tobytes(garbage=3, deflate=True, no_new_id=True))


def photo_png(seed: int, stamp: str) -> bytes:
    """Рисует условную фотографию с отметкой даты и времени в углу.

    Картинка состоит из прямоугольников и кругов случайных цветов. Одинаковый
    `seed` даёт одинаковую картинку, разный даёт заметно разную.

    Args:
        seed: Зерно генератора случайных чисел.
        stamp: Отметка, как её ставит камера, например «22.10.2026 11:05».

    Returns:
        PNG размером 640 на 480 точек.
    """
    rng = random.Random(seed)
    canvas = pymupdf.open()
    page = canvas.new_page(width=320, height=240)
    page.draw_rect(page.rect, color=None, fill=_color(rng))
    for _ in range(6):
        x, y = rng.uniform(0, 280), rng.uniform(0, 200)
        if rng.random() < 0.5:
            rect = pymupdf.Rect(x, y, x + rng.uniform(30, 120), y + rng.uniform(20, 80))
            page.draw_rect(rect, color=None, fill=_color(rng))
        else:
            page.draw_circle((x, y), rng.uniform(10, 40), color=None, fill=_color(rng))
    page.insert_text((180, 228), stamp, fontname="helv", fontsize=14, color=(1, 0.55, 0))
    return page.get_pixmap(dpi=144).tobytes("png")


def _color(rng: random.Random) -> tuple[float, float, float]:
    """Выбирает случайный цвет RGB.

    Args:
        rng: Генератор случайных чисел.

    Returns:
        Три доли от 0 до 1.
    """
    return (rng.random(), rng.random(), rng.random())
