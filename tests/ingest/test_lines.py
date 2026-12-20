"""Сборка строк из слов по координатам (задача 3.1).

`build_lines` получает слова одной страницы в любом порядке и возвращает
строки сверху вниз, слова в строке слева направо. Номера строк раздаёт
отдельный проход по документу, здесь они не проверяются.
"""

from auditor.ingest.lines import build_lines
from auditor.models import BBox, Word


def _word(text: str, x0: float, y0: float, x1: float, y1: float) -> Word:
    return Word(text=text, bbox=BBox(x0=x0, y0=y0, x1=x1, y1=y1))


def test_same_height_words_form_line_left_to_right() -> None:
    """Слова одной высоты собираются в строку слева направо."""
    words = [
        _word("500,00", 200, 100, 240, 112),
        _word("1", 20, 100, 26, 112),
        _word("Услуга", 60, 100, 100, 112),
    ]

    [line] = build_lines(words, page=3)

    assert line.text == "1 Услуга 500,00"
    assert [word.text for word in line.words] == ["1", "Услуга", "500,00"]
    assert line.page == 3
    assert line.channel == "text"


def test_line_bbox_covers_all_words() -> None:
    """Рамка строки охватывает все слова."""
    words = [_word("а", 20, 101, 30, 112), _word("б", 50, 99, 60, 110)]

    [line] = build_lines(words, page=1)

    assert line.bbox == BBox(x0=20, y0=99, x1=60, y1=112)


def test_superscript_stays_in_its_line() -> None:
    # «м» и поднятая «2» мельче основного текста, но по вертикали перекрываются с ним.
    """Верхний индекс остаётся в своей строке."""
    words = [
        _word("площадь", 100, 100, 140, 112),
        _word("м", 145, 100, 152, 112),
        _word("2", 152, 98, 156, 105),
    ]

    lines = build_lines(words, page=1)

    assert [line.text for line in lines] == ["площадь м 2"]


def test_superscript_overlapping_word_stays_after_it() -> None:
    # Рамка «2» начинается на 0,5 пт левее правого края «м».
    """Верхний индекс с заходом рамки на слово остаётся после него."""
    words = [
        _word("площадь", 100, 100, 140, 112),
        _word("м", 145, 100, 152, 112),
        _word("2", 151.5, 98, 155.5, 105),
    ]

    lines = build_lines(words, page=1)

    assert [line.text for line in lines] == ["площадь м 2"]


def test_close_lines_do_not_merge() -> None:
    # Перекрытие по вертикали 2 пт при высоте строки 12 пт.
    """Близкие строки не сливаются."""
    words = [
        _word("вторая", 20, 110, 60, 122),
        _word("первая", 20, 100, 60, 112),
    ]

    lines = build_lines(words, page=1)

    assert [line.text for line in lines] == ["первая", "вторая"]


def test_multiline_cell_read_fully_before_neighbor() -> None:
    # Ячейка в две строки рядом с однострочной, выровненной по середине строки таблицы.
    """Многострочная ячейка читается целиком до соседней."""
    words = [
        _word("Подготовка", 20, 100, 70, 112),
        _word("отчёта", 73, 100, 100, 112),
        _word("по", 20, 110, 30, 122),
        _word("проекту", 33, 110, 70, 122),
        _word("услуга", 150, 105, 180, 117),
        _word("1", 200, 105, 206, 117),
    ]

    [line] = build_lines(words, page=1)

    assert line.text == "Подготовка отчёта по проекту услуга 1"


def test_two_multiline_cells_do_not_interleave() -> None:
    """Две многострочные ячейки не перемешиваются."""
    words = [
        _word("левая", 20, 100, 50, 112),
        _word("первая", 53, 100, 90, 112),
        _word("левая", 20, 110, 50, 122),
        _word("вторая", 53, 110, 90, 122),
        _word("правая", 150, 100, 185, 112),
        _word("первая", 188, 100, 225, 112),
        _word("правая", 150, 110, 185, 122),
        _word("вторая", 188, 110, 225, 122),
        _word("итог", 260, 105, 285, 117),
    ]

    [line] = build_lines(words, page=1)

    assert line.text == "левая первая левая вторая правая первая правая вторая итог"


def test_no_words_no_lines() -> None:
    """Без слов строк нет."""
    assert build_lines([], page=1) == []
