"""Чтение PDF через PyMuPDF: открытие файла и слова страницы с рамками после поворота.

`get_text("words")` делит текст только по пробелам. Если текст двух соседних
ячеек таблицы стоит вплотную к их общей границе, он приходит одним словом
(в ФО договора 1 «№» из ячейки «Сч. №» слеплен с номером счёта). Такое слово
делится по символам на видимой вертикальной линии, которая проходит между
символами. Вся проверка идёт в видимых координатах страницы: на странице
с флагом поворота текст для читателя стоит прямо, а в координатах
неповёрнутой страницы идёт вертикально. Линия через символ (рамка штампа, кнопка на распечатке
веб-страницы) и невидимая граница (белая заливка ячейки) слово не делят:
на документах заказчика это дало бы ложные деления вроде «юр|идически».
"""

from pathlib import Path
from typing import Any

import pymupdf

from auditor.ingest import params
from auditor.ingest.noise import clean_text, is_stamp_block, is_stamp_line
from auditor.models import BBox, Word

_Ruling = tuple[float, float, float]
"""Вертикальная линия: x, верх, низ в видимых координатах страницы."""

_Char = tuple[float, float, str]
"""Символ слова: левый и правый край в видимых координатах страницы, знак."""


def open_pdf(path: Path) -> pymupdf.Document:
    """Открывает PDF; файл, зашифрованный без пароля, открывается пустым паролем.

    Args:
        path: Путь к PDF.

    Returns:
        Открытый документ.

    Raises:
        ValueError: Файл требует пароль, а пустой не подходит.
    """
    doc = pymupdf.open(path)
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise ValueError(f"PDF защищён паролем: {path.name}")
    return doc


def _is_dark(color: Any) -> bool:
    """Цвет задан и темнее порога `params.DARK_LEVEL`."""
    if not color:
        return False
    return sum(color) / len(color) < params.DARK_LEVEL


def visible_rulings(page: pymupdf.Page) -> list[_Ruling]:
    """Собирает видимые вертикальные линии страницы в видимых координатах.

    Линия видима, если у неё тёмная обводка; тонкий прямоугольник шириной
    до `params.RULING_MAX_WIDTH`, если у него тёмная обводка или заливка;
    у крупного прямоугольника берутся левая и правая стороны, если у него
    тёмная обводка. Цвета CMYK PyMuPDF отдаёт уже в RGB. Вертикальность
    оценивается после поворота, как линию видит читатель.

    Args:
        page: Страница PyMuPDF.

    Returns:
        Линии в пунктах после поворота, начало координат слева сверху.
    """
    to_visible = page.rotation_matrix
    max_width, min_height = params.RULING_MAX_WIDTH, params.RULING_MIN_HEIGHT
    rulings: list[_Ruling] = []
    for path in page.get_drawings():
        kind = path.get("type") or ""
        stroke = "s" in kind and _is_dark(path.get("color"))
        fill = "f" in kind and _is_dark(path.get("fill"))
        for item in path["items"]:
            if item[0] == "l" and stroke:
                start, end = item[1] * to_visible, item[2] * to_visible
                if abs(start.x - end.x) <= max_width and abs(start.y - end.y) > min_height:
                    top, bottom = sorted((start.y, end.y))
                    rulings.append(((start.x + end.x) / 2, top, bottom))
            elif item[0] == "re":
                rect = (item[1] * to_visible).normalize()
                if rect.height <= min_height:
                    continue
                if rect.width <= max_width and (stroke or fill):
                    rulings.append(((rect.x0 + rect.x1) / 2, rect.y0, rect.y1))
                elif rect.width > max_width and stroke:
                    rulings.append((rect.x0, rect.y0, rect.y1))
                    rulings.append((rect.x1, rect.y0, rect.y1))
    return rulings


def _crossing(box: BBox, rulings: list[_Ruling]) -> list[float]:
    """Координаты линий, которые проходят внутри рамки слова и перекрывают его по высоте."""
    height = box.y1 - box.y0
    found = []
    for x, top, bottom in rulings:
        inside = box.x0 + params.RULING_EDGE < x < box.x1 - params.RULING_EDGE
        overlap = min(box.y1, bottom) - max(box.y0, top)
        if inside and overlap > params.RULING_WORD_SHARE * height:
            found.append(x)
    return found


def _word_chars(rawdict: dict, raw: tuple, to_visible: pymupdf.Matrix) -> list[_Char]:
    """Символы слова из `rawdict` в видимых координатах, слева направо.

    Символ относится к слову, если он в той же строке блока и его центр
    лежит в рамке слова (обе рамки в координатах неповёрнутой страницы).
    """
    rect = pymupdf.Rect(raw[:4])
    block_no, line_no = raw[5], raw[6]
    blocks = rawdict["blocks"]
    if block_no >= len(blocks):
        return []
    lines = blocks[block_no].get("lines", [])
    if line_no >= len(lines):
        return []
    chars = []
    for span in lines[line_no]["spans"]:
        for char in span["chars"]:
            box = pymupdf.Rect(char["bbox"])
            center = pymupdf.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
            if rect.contains(center) and not char["c"].isspace():
                seen = (box * to_visible).normalize()
                chars.append((seen.x0, seen.x1, char["c"]))
    return sorted(chars)


def _split(text: str, box: BBox, chars: list[_Char], cuts: list[float]) -> list[Word]:
    """Делит слово на части по линиям, которые проходят между символами.

    Returns:
        Части слова с рамками в видимых координатах; высота у всех частей
        как у слова. Если символы не сходятся с текстом слова или ни одна
        линия не идёт между символами, слово возвращается целым.
    """
    whole = [Word(text=text, bbox=box)]
    if "".join(c for _, _, c in chars) != text:
        return whole
    tolerance = params.GAP_TOLERANCE
    gaps = {
        index
        for index in range(1, len(chars))
        for x in cuts
        if chars[index - 1][1] <= x + tolerance and chars[index][0] >= x - tolerance
    }
    if not gaps:
        return whole
    parts = []
    start = 0
    for end in [*sorted(gaps), len(chars)]:
        piece = chars[start:end]
        parts.append(
            Word(
                text="".join(c for _, _, c in piece),
                bbox=BBox(x0=piece[0][0], y0=box.y0, x1=piece[-1][1], y1=box.y1),
            )
        )
        start = end
    return parts


def _visible_bbox(raw: tuple, to_visible: pymupdf.Matrix) -> BBox:
    """Переводит рамку из координат неповёрнутой страницы в видимые."""
    rect = (pymupdf.Rect(raw[:4]) * to_visible).normalize()
    return BBox(x0=rect.x0, y0=rect.y0, x1=rect.x1, y1=rect.y1)


def _stamp_parts(page: pymupdf.Page) -> tuple[set[int], set[tuple[int, int]]]:
    """Находит штампы подписи в текстовом слое страницы.

    Returns:
        Номера блоков-штампов целиком и пары (блок, строка) для строк штампа
        внутри других блоков; номера те же, что у `get_text("words")`.
    """
    blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_WORDS)["blocks"]
    whole: set[int] = set()
    single: set[tuple[int, int]] = set()
    for number, block in enumerate(blocks):
        lines = ["".join(span["text"] for span in line["spans"]) for line in block.get("lines", [])]
        if is_stamp_block(lines):
            whole.add(number)
            continue
        single.update((number, index) for index, text in enumerate(lines) if is_stamp_line(text))
    return whole, single


def page_words(page: pymupdf.Page) -> tuple[list[Word], bool]:
    """Отдаёт слова страницы с рамками в пунктах после поворота.

    Слова из одних пробельных символов отбрасываются, из текста слов убираются
    символы нулевой ширины. Блоки штампов электронной подписи выбрасываются
    целиком (`noise.is_stamp_block`), строки штампа внутри других блоков
    по отдельности (`noise.is_stamp_line`). Склеенные слова делятся на видимых
    линиях между символами (см. описание модуля); `rawdict` читается только
    на страницах, где линия прошла внутри слова.

    Args:
        page: Страница PyMuPDF.

    Returns:
        Слова в порядке текстового слоя (начало координат слева сверху)
        и признак того, что у страницы есть текстовый слой, считая штампы.
    """
    raws = [raw for raw in page.get_text("words") if raw[4].strip()]
    if not raws:
        return [], False
    stamp_blocks, stamp_lines = _stamp_parts(page)
    raws = [
        raw for raw in raws if raw[5] not in stamp_blocks and (raw[5], raw[6]) not in stamp_lines
    ]
    to_visible = page.rotation_matrix
    rulings = visible_rulings(page)
    rawdict: dict | None = None
    result: list[Word] = []
    for raw in raws:
        box = _visible_bbox(raw, to_visible)
        cuts = _crossing(box, rulings)
        if not cuts:
            pieces = [Word(text=raw[4], bbox=box)]
        else:
            if rawdict is None:
                rawdict = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_WORDS)
            pieces = _split(raw[4], box, _word_chars(rawdict, raw, to_visible), cuts)
        for piece in pieces:
            piece.text = clean_text(piece.text)
            if piece.text.strip():
                result.append(piece)
    return result, True
