"""Сборка строк из слов по координатам и сквозная нумерация строк документа.

Порядок слов в текстовом слое PDF не совпадает с порядком чтения: ячейки
таблицы могут идти справа налево или раньше заголовка. Поэтому строки
собираются только по геометрии: слова группируются по вертикали и внутри
строки упорядочиваются слева направо.
"""

from collections.abc import Sequence

from auditor.ingest import params
from auditor.models import BBox, Line, Page, Word


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    """Длина пересечения отрезков [a0, a1] и [b0, b1]; 0, если они не пересекаются."""
    return max(0.0, min(a1, b1) - max(a0, b0))


def _union(boxes: Sequence[BBox]) -> BBox:
    """Рамка, охватывающая все рамки списка."""
    return BBox(
        x0=min(box.x0 for box in boxes),
        y0=min(box.y0 for box in boxes),
        x1=max(box.x1 for box in boxes),
        y1=max(box.y1 for box in boxes),
    )


def _center(word: Word) -> float:
    """Центр слова по вертикали."""
    return (word.bbox.y0 + word.bbox.y1) / 2


def _sublines(words: Sequence[Word]) -> list[list[Word]]:
    """Делит слова строки на строки текста: центры ближе доли `params.SUBLINE_SHARE` высоты."""
    groups: list[list[Word]] = []
    for word in sorted(words, key=_center):
        height = word.bbox.y1 - word.bbox.y0
        if groups and abs(_center(word) - _center(groups[-1][-1])) <= params.SUBLINE_SHARE * height:
            groups[-1].append(word)
        else:
            groups.append([word])
    return groups


def _chunks(subline: list[Word]) -> list[list[Word]]:
    """Режет строку текста на куски по разрывам шире доли `params.CELL_GAP_SHARE` высоты."""
    ordered = sorted(subline, key=lambda w: w.bbox.x0)
    pieces = [[ordered[0]]]
    for previous, word in zip(ordered, ordered[1:], strict=False):
        height = max(word.bbox.y1 - word.bbox.y0, previous.bbox.y1 - previous.bbox.y0)
        if word.bbox.x0 - previous.bbox.x1 > params.CELL_GAP_SHARE * height:
            pieces.append([word])
        else:
            pieces[-1].append(word)
    return pieces


def _reading_order(words: Sequence[Word]) -> list[Word]:
    """Упорядочивает слова одной строки так, чтобы текст каждой ячейки шёл подряд.

    Если строка состоит из одной строки текста, слова идут слева направо.
    Если в ней несколько строк текста (многострочная ячейка рядом
    с однострочной), каждая строка текста режется на куски по крупным
    разрывам; куски, перекрытые по горизонтали не меньше чем на долю
    `params.COLUMN_OVERLAP_SHARE` ширины более узкого, считаются одним
    столбцом (верхний индекс, рамка которого чуть заходит на соседнее
    слово, в столбец к нему не попадает).
    Столбцы идут слева направо, куски внутри столбца сверху вниз.
    """
    sublines = _sublines(words)
    if len(sublines) == 1:
        return sorted(words, key=lambda w: (w.bbox.x0, w.bbox.y0))
    pieces = [piece for subline in sublines for piece in _chunks(subline)]
    spans = [(piece[0].bbox.x0, max(w.bbox.x1 for w in piece)) for piece in pieces]
    column = list(range(len(pieces)))

    def root(index: int) -> int:
        while column[index] != index:
            column[index] = column[column[index]]
            index = column[index]
        return index

    share = params.COLUMN_OVERLAP_SHARE
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            overlap = min(spans[i][1], spans[j][1]) - max(spans[i][0], spans[j][0])
            narrower = min(spans[i][1] - spans[i][0], spans[j][1] - spans[j][0])
            if overlap > 0 and overlap >= share * narrower:
                column[root(i)] = root(j)
    columns: dict[int, list[int]] = {}
    for index in range(len(pieces)):
        columns.setdefault(root(index), []).append(index)
    ordered: list[Word] = []
    for members in sorted(columns.values(), key=lambda m: min(spans[i][0] for i in m)):
        for index in sorted(members, key=lambda i: (_center(pieces[i][0]), spans[i][0])):
            ordered.extend(pieces[index])
    return ordered


def build_lines(words: Sequence[Word], page: int) -> list[Line]:
    """Собирает строки страницы из слов.

    Слова перебираются по центру сверху вниз. Слово входит в последнюю
    строку, если перекрывает её по вертикали не меньше чем на долю
    `params.LINE_OVERLAP` от высоты меньшего из двух; иначе начинает новую
    строку. Порядок слов внутри строки задаёт `_reading_order`, текст склеивается через
    пробел. Строка таблицы с разрывами между ячейками остаётся одной строкой.
    Если многострочная ячейка попала в строку целиком (соседняя ячейка
    выровнена по середине), её текст идёт подряд, а не вперемешку
    со строками соседней ячейки.

    Ограничения: многострочная ячейка, строки которой не перекрываются
    с соседними ячейками, встаёт несколькими строками. Разрыв шире
    `params.CELL_GAP_SHARE` высоты внутри строки текста многострочной ячейки
    делит её на два столбца, и порядок слов может нарушиться
    («aaa cc bbb» вместо «aaa bbb cc»). Две колонки текста на одной высоте
    сливаются в одну строку.

    Args:
        words: Слова одной страницы в любом порядке; рамки после поворота.
        page: Номер страницы с 1.

    Returns:
        Строки сверху вниз с каналом `text`. Номер `id` у всех равен 0:
        его раздаёт `number_lines` после того, как собраны все строки документа.
    """
    groups: list[list[Word]] = []
    band = (0.0, 0.0)
    for word in sorted(words, key=lambda w: ((w.bbox.y0 + w.bbox.y1) / 2, w.bbox.x0)):
        top, bottom = word.bbox.y0, word.bbox.y1
        if groups:
            shortest = min(bottom - top, band[1] - band[0])
            if _overlap(top, bottom, *band) >= params.LINE_OVERLAP * shortest:
                groups[-1].append(word)
                band = (min(band[0], top), max(band[1], bottom))
                continue
        groups.append([word])
        band = (top, bottom)

    lines = []
    for group in groups:
        ordered = _reading_order(group)
        lines.append(
            Line(
                id=0,
                page=page,
                text=" ".join(word.text for word in ordered),
                bbox=_union([word.bbox for word in ordered]),
                channel="text",
                words=ordered,
            )
        )
    return lines


def number_lines(pages: Sequence[Page]) -> None:
    """Раздаёт строкам документа сквозные номера с 1.

    Порядок: страницы по возрастанию, на странице сначала строки
    `Page.lines`, затем строки встроенных изображений в порядке
    `Page.images`. Номера меняются на месте.

    Args:
        pages: Страницы документа по порядку.
    """
    next_id = 1
    for page in pages:
        streams = [page.lines, *(image.lines for image in page.images)]
        for stream in streams:
            for line in stream:
                line.id = next_id
                next_id += 1
