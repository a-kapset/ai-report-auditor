"""Разбор PDF: слова, строки, поворот, размеры страницы и PNG.

Ожидаемые значения взяты из соглашений
раздела 5 `docs/architecture.md`: рамки в пунктах после поворота, начало
координат слева сверху, номера строк сквозные по документу.
"""

import hashlib
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from auditor import ingest
from auditor.models import Line, ParsedDocument
from tests.ingest.pdfs import FONT_NAME, new_page, put, text_width

SavePdf = Callable[[pymupdf.Document, str], Path]

RENDER_DPI = 150
"""Dpi PNG страницы."""


def _all_lines(doc: ParsedDocument) -> list[Line]:
    return [line for page in doc.pages for line in page.lines]


def _draw_cell(page: pymupdf.Page, x0: float, y0: float, x1: float, y1: float) -> None:
    page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), width=0.5)


def test_table_row_forms_one_line_left_to_right(save_pdf: SavePdf) -> None:
    """Строка таблицы собирается в одну строку слева направо."""
    doc = pymupdf.open()
    page = new_page(doc)
    cells = [(20, "1"), (60, "Услуга"), (180, "500,00")]
    for x, _ in cells:
        _draw_cell(page, x, 40, x + (40 if x == 20 else 120), 60)
    # В текстовом слое ячейки идут справа налево, как в перемешанных таблицах заказчика.
    for x, text in reversed(cells):
        put(page, x + 3, 54, text)

    parsed = ingest.parse(save_pdf(doc, "table.pdf"))

    lines = parsed.pages[0].lines
    assert [line.text for line in lines] == ["1 Услуга 500,00"]
    assert [word.text for word in lines[0].words] == ["1", "Услуга", "500,00"]


def test_text_tight_to_cell_boundary_not_merged(save_pdf: SavePdf) -> None:
    # Без деления get_text("words") отдаёт здесь «140» и «000,00» (проверено на PyMuPDF 1.28).
    """Текст вплотную к границе ячейки не склеивается."""
    doc = pymupdf.open()
    page = new_page(doc)
    border = 150.0
    _draw_cell(page, 100, 40, border, 60)
    _draw_cell(page, border, 40, 250, 60)
    put(page, border - text_width("1"), 54, "1")
    put(page, border, 54, "40 000,00")

    parsed = ingest.parse(save_pdf(doc, "glued.pdf"))

    lines = parsed.pages[0].lines
    assert len(lines) == 1
    assert [word.text for word in lines[0].words] == ["1", "40", "000,00"]
    assert lines[0].text == "1 40 000,00"
    left, right = lines[0].words[0], lines[0].words[1]
    assert left.bbox.x1 <= border + 0.5
    assert right.bbox.x0 >= border - 0.5


def test_line_through_letter_does_not_split_word(save_pdf: SavePdf) -> None:
    # Рамка штампа или кнопки поверх текста: линия задевает символ, а не идёт между символами.
    """Линия через букву не делит слово."""
    doc = pymupdf.open()
    page = new_page(doc)
    x = 100.0
    put(page, x, 54, "юридически")
    middle = x + text_width("ю") + text_width("р") / 2
    page.draw_line((middle, 40), (middle, 60), width=0.5)

    [line] = ingest.parse(save_pdf(doc, "stamp.pdf")).pages[0].lines

    assert [word.text for word in line.words] == ["юридически"]


def test_invisible_boundary_does_not_split_word(save_pdf: SavePdf) -> None:
    # Белая заливка ячейки из выгрузки Word: граница проходит между буквами, но её не видно.
    """Невидимая граница не делит слово."""
    doc = pymupdf.open()
    page = new_page(doc)
    x = 100.0
    border = x + text_width("юр")
    page.draw_rect(pymupdf.Rect(border, 40, 250, 60), color=None, fill=(1, 1, 1))
    put(page, x, 54, "юридически")

    [line] = ingest.parse(save_pdf(doc, "white.pdf")).pages[0].lines

    assert [word.text for word in line.words] == ["юридически"]


def _glued_page(doc: pymupdf.Document) -> tuple[pymupdf.Page, float]:
    """Страница с «1» и «40 000,00» вплотную к общей границе x = 150 без линии."""
    page = new_page(doc)
    border = 150.0
    put(page, border - text_width("1"), 54, "1")
    put(page, border, 54, "40 000,00")
    return page, border


def test_thin_white_cmyk_fill_does_not_split_word(save_pdf: SavePdf) -> None:
    # PyMuPDF 1.28 отдаёт цвета CMYK из get_drawings уже в RGB; тест держит это поведение.
    """Тонкая белая заливка CMYK не делит слово."""
    doc = pymupdf.open()
    page, border = _glued_page(doc)
    page.draw_rect(pymupdf.Rect(border - 0.3, 40, border + 0.3, 60), color=None, fill=(0, 0, 0, 0))

    [line] = ingest.parse(save_pdf(doc, "cmyk_white.pdf")).pages[0].lines

    assert [word.text for word in line.words] == ["140", "000,00"]


def test_black_cmyk_line_splits_merged_word(save_pdf: SavePdf) -> None:
    """Чёрная линия CMYK делит склеенное слово."""
    doc = pymupdf.open()
    page, border = _glued_page(doc)
    page.draw_line((border, 40), (border, 60), color=(0, 0, 0, 1), width=0.5)

    [line] = ingest.parse(save_pdf(doc, "cmyk_black.pdf")).pages[0].lines

    assert [word.text for word in line.words] == ["1", "40", "000,00"]


@pytest.mark.parametrize("rotation", [90, 270])
def test_merge_on_rotated_page_is_split(save_pdf: SavePdf, rotation: int) -> None:
    # Альбомная страница с флагом поворота: для читателя текст стоит прямо,
    # а в координатах неповёрнутой страницы идёт вертикально.
    """Склейка на повёрнутой странице делится."""
    doc = pymupdf.open()
    page = new_page(doc)
    page.set_rotation(rotation)
    to_raw = page.derotation_matrix
    border = 150.0

    def put_visible(x: float, text: str) -> None:
        point = pymupdf.Point(x, 54) * to_raw
        page.insert_text(point, text, fontname=FONT_NAME, fontsize=10, rotate=rotation)

    page.draw_line(pymupdf.Point(border, 40) * to_raw, pymupdf.Point(border, 60) * to_raw)
    put_visible(border - text_width("1"), "1")
    put_visible(border, "40 000,00")

    [line] = ingest.parse(save_pdf(doc, f"glued_rot{rotation}.pdf")).pages[0].lines

    assert [word.text for word in line.words] == ["1", "40", "000,00"]


def _dark_pixels(pix: pymupdf.Pixmap) -> list[tuple[int, int]]:
    """Координаты тёмных пикселей PNG; фон страницы белый."""
    samples = pix.samples
    n = pix.n
    dark = []
    for y in range(pix.height):
        row = y * pix.stride
        for x in range(pix.width):
            offset = row + x * n
            if sum(samples[offset : offset + 3]) < 3 * 128:
                dark.append((x, y))
    return dark


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_word_bbox_on_rotated_page_lands_on_word_in_png(save_pdf: SavePdf, rotation: int) -> None:
    """Рамка слова на повёрнутой странице попадает на слово в PNG."""
    doc = pymupdf.open()
    page = new_page(doc, width=200, height=100)
    put(page, 20, 60, "Жук", size=30)
    page.set_rotation(rotation)

    parsed = ingest.parse(save_pdf(doc, f"rot{rotation}.pdf"))

    parsed_page = parsed.pages[0]
    [line] = parsed_page.lines
    [word] = line.words
    assert word.text == "Жук"
    pix = pymupdf.Pixmap(str(parsed_page.render_path))
    scale = parsed_page.render_dpi / 72
    dark = _dark_pixels(pix)
    assert dark, "на PNG нет текста"
    # Все тёмные пиксели лежат в рамке слова с запасом в 2 пт на сглаживание.
    pad = 2
    x0, y0 = (word.bbox.x0 - pad) * scale, (word.bbox.y0 - pad) * scale
    x1, y1 = (word.bbox.x1 + pad) * scale, (word.bbox.y1 + pad) * scale
    outside = [(x, y) for x, y in dark if not (x0 <= x <= x1 and y0 <= y <= y1)]
    assert outside == []


def test_page_dimensions_given_after_rotation(save_pdf: SavePdf) -> None:
    """Размеры страницы даны после поворота."""
    doc = pymupdf.open()
    page = new_page(doc, width=200, height=100)
    put(page, 20, 60, "Текст")
    page.set_rotation(90)

    parsed_page = ingest.parse(save_pdf(doc, "landscape.pdf")).pages[0]

    assert (parsed_page.width, parsed_page.height) == (100, 200)
    assert parsed_page.rotation == 90


def test_page_png_rendered_at_150_dpi(save_pdf: SavePdf) -> None:
    """PNG страницы отрисован на 150 dpi."""
    doc = pymupdf.open()
    page = new_page(doc, width=144, height=72)
    put(page, 10, 40, "Текст")

    parsed_page = ingest.parse(save_pdf(doc, "small.pdf")).pages[0]

    assert parsed_page.render_dpi == RENDER_DPI
    assert parsed_page.render_path.is_file()
    pix = pymupdf.Pixmap(str(parsed_page.render_path))
    assert (pix.width, pix.height) == (300, 150)


def test_line_numbers_sequential_across_document(save_pdf: SavePdf) -> None:
    """Номера строк сквозные по документу."""
    doc = pymupdf.open()
    first = new_page(doc)
    for index, y in enumerate((40, 70, 100), start=1):
        put(first, 20, y, f"Первая страница, строка {index}")
    second = new_page(doc)
    for index, y in enumerate((40, 70), start=1):
        put(second, 20, y, f"Вторая страница, строка {index}")

    parsed = ingest.parse(save_pdf(doc, "two_pages.pdf"))

    lines = _all_lines(parsed)
    assert [line.id for line in lines] == [1, 2, 3, 4, 5]
    assert [line.page for line in lines] == [1, 1, 1, 2, 2]
    assert [page.number for page in parsed.pages] == [1, 2]
    assert lines[0].text == "Первая страница, строка 1"
    assert lines[3].text == "Вторая страница, строка 1"


def test_page_lines_go_top_to_bottom(save_pdf: SavePdf) -> None:
    """Строки страницы идут сверху вниз."""
    doc = pymupdf.open()
    page = new_page(doc)
    put(page, 20, 120, "Нижняя")
    put(page, 20, 40, "Верхняя")

    lines = ingest.parse(save_pdf(doc, "order.pdf")).pages[0].lines

    assert [line.text for line in lines] == ["Верхняя", "Нижняя"]


def test_text_layer_lines_marked_with_text_channel(save_pdf: SavePdf) -> None:
    """Строки текстового слоя помечены каналом text."""
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, "Текст")

    [line] = ingest.parse(save_pdf(doc, "channel.pdf")).pages[0].lines

    assert line.channel == "text"


def test_doc_id_equals_first_eight_sha256_chars(save_pdf: SavePdf) -> None:
    """doc_id равен первым восьми знакам sha256."""
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, "Текст")
    path = save_pdf(doc, "hash.pdf")
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    parsed = ingest.parse(path)

    assert parsed.sha256 == expected
    assert parsed.doc_id == expected[:8]
    assert parsed.path == path


def test_page_without_text_is_unread(save_pdf: SavePdf) -> None:
    """Страница без текста непрочитана."""
    doc = pymupdf.open()
    new_page(doc)

    parsed_page = ingest.parse(save_pdf(doc, "empty.pdf")).pages[0]

    assert parsed_page.has_text_layer is False
    assert parsed_page.readable is False
    assert parsed_page.lines == []


def test_page_with_text_is_read(save_pdf: SavePdf) -> None:
    """Страница с текстом прочитана."""
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, "Текст")

    parsed_page = ingest.parse(save_pdf(doc, "text.pdf")).pages[0]

    assert parsed_page.has_text_layer is True
    assert parsed_page.readable is True
