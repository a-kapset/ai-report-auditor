"""Различает порядковые номера ФО и явные ссылки на пункты калькуляции."""

import re
from collections import defaultdict
from typing import Literal

from auditor.match._fields import canonical_number, grounded_value
from auditor.models import BBox, FinTableRow, Kit, Line, Segment, Word, WorkItem

_ORDINAL = re.compile(r"(?:^|\s)№\s*(?:п\s*/\s*п\.?)?\s*$")
_POINT_LABEL = re.compile(
    r"(?:^|\s)(?:номер|№)\s*п(?:ункта|\.?)(?:\s*(?P<calc>кальк(?:уляции|\.?)))?\s*$"
)
_DOTTED_POINT = re.compile(r"[0-9]+(?:\.[0-9]+)*\.")
_PRINTED_ORDINAL = re.compile(r"^\s*(\d+)\.?(?=\s|$)")
_MIN_ANCHORS = 3
"""Минимум независимых подтверждений, чтобы перестановки двух названий не хватало."""


def fin_number_roles(kit: Kit) -> tuple[set[str], set[str]]:
    """Проверяет назначение первой графы отдельно в каждом сегменте ФО.

    Для порядковых номеров нужны заголовок «№», «№ п/п» или пустая графа рядом с «Наименованием»,
    подтверждённый ряд 1..N в документе и строгое большинство разных работ
    с точными названиями и иными номерами. Порядковая графа обозначает место
    в ФО, поэтому её номер не участвует в сравнении номеров пунктов.

    Args:
        kit: Комплект с одним источником калькуляции и таблицами ФО.

    Returns:
        Два множества ID строк. Первое для порядковых номеров, второе для
        явных ссылок на пункт калькуляции. Остальные строки идут по обычным правилам.
    """
    if not kit.fin_rows or len({item.doc_id for item in kit.work_items}) != 1:
        return set(), set()
    by_title = _distinct_titles(kit.work_items)
    ordinal: set[str] = set()
    references: set[str] = set()
    for segment in kit.segments:
        if segment.kind != "fin_table":
            continue
        rows = [
            row
            for row in kit.fin_rows
            if row.doc_id == segment.doc_id
            and segment.page_from <= row.page_from <= row.page_to <= segment.page_to
        ]
        if not rows:
            continue
        role = _number_role(kit, segment, rows)
        if role == "reference":
            references.update(row.id for row in rows)
            continue
        if role != "ordinal" or len(rows) < _MIN_ANCHORS:
            continue
        anchors: set[str] = set()
        for row in rows:
            target = by_title.get(_title(row))
            if target is not None and target != point_number(canonical_number(row.number, row)):
                anchors.add(target)
        if len(anchors) >= _MIN_ANCHORS and 2 * len(anchors) > len(rows):
            ordinal.update(row.id for row in rows)
    return ordinal, references


def _title(row: WorkItem | FinTableRow) -> str:
    """Нормализует только пробелы и регистр подтверждённого наименования."""
    return " ".join((grounded_value(row.name, row) or "").lower().split())


def _distinct_titles(items: list[WorkItem]) -> dict[str, str]:
    """Оставляет названия, которые в калькуляции встречаются ровно один раз."""
    numbers: dict[str, list[str | None]] = defaultdict(list)
    for item in items:
        if title := _title(item):
            numbers[title].append(point_number(canonical_number(item.number, item)))
    return {
        title: values[0]
        for title, values in numbers.items()
        if len(values) == 1 and values[0] is not None
    }


def point_number(number: str | None) -> str | None:
    """Снимает только одну оформительскую точку в конце числового номера пункта.

    Args:
        number: Канонический номер из подтверждённого поля.

    Returns:
        Ключ сравнения без изменения исходных полей и номеров документов.
    """
    if number is not None and _DOTTED_POINT.fullmatch(number):
        return number[:-1]
    return number


def _number_role(
    kit: Kit, segment: Segment, rows: list[FinTableRow]
) -> Literal["ordinal", "reference"] | None:
    """Сначала проверяет заголовок графы, затем физический ряд для нумерации ФО."""
    documents = [doc for doc in kit.documents if doc.doc_id == segment.doc_id]
    if len(documents) != 1:
        return None
    lines = {
        (page.number, line.id): line
        for page in documents[0].pages
        if page.readable and segment.page_from <= page.number <= segment.page_to
        for line in page.lines
    }
    positions: dict[tuple[int, int], FinTableRow] = {}
    for row in rows:
        evidence = row.number.evidence
        if grounded_value(row.number, row) is None:
            continue
        if evidence is None or not evidence.line_ids:
            return None
        key = (evidence.page, min(evidence.line_ids))
        if key not in lines or key in positions:
            return None
        positions[key] = row
    if not positions:
        return None
    ordered = sorted(positions)
    page, first_id = ordered[0]
    heading = [line for (p, i), line in sorted(lines.items()) if p == page and i < first_id]
    # В ближайшей строке шапки берём первое «Наименование». Знак №
    # или часть заголовка графы могут быть на предыдущей строке.
    for i in reversed(range(len(heading))):
        if label := re.search(r"\bнаименование\b", heading[i].text, re.IGNORECASE):
            previous = " ".join(line.text for line in heading[:i])
            prefix = (previous + " " + heading[i].text[: label.start()]).casefold()
            break
    else:
        return None
    point = _POINT_LABEL.search(prefix)
    if point is not None and point["calc"]:
        return "reference"
    columns = _heading_columns(heading, positions[ordered[0]])
    if columns is not None and _wrapped_point_heading(*columns):
        return "reference"
    # Для собственной нумерации нужно проверить ряд целиком.
    if point is not None or len(positions) != len(rows):
        return None
    if not _ORDINAL.search(prefix) and not _blank_number_heading(columns):
        return None
    for i, key in enumerate(ordered, 1):
        row = positions[key]
        number = point_number(canonical_number(row.number, row))
        printed = _PRINTED_ORDINAL.match(lines[key].text)
        if printed is None or printed[1] != number or number != str(i):
            return None
    return "ordinal"


def _heading_columns(heading: list[Line], first: FinTableRow) -> tuple[BBox, list[Word]] | None:
    """Находит «Наименование» и слова в расположенной слева графе номера."""
    number = first.number.evidence
    name = first.name.evidence
    if (
        number is None
        or number.bbox is None
        or name is None
        or name.bbox is None
        or grounded_value(first.name, first) is None
        or number.page != name.page
        or number.bbox.x1 > name.bbox.x0
    ):
        return None
    words = [word for line in heading for word in line.words]
    labels = [
        word.bbox
        for word in words
        if word.text.casefold() == "наименование"
        and name.bbox.x0 <= word.bbox.x0 < name.bbox.x1
        and word.bbox.y1 <= name.bbox.y0
    ]
    if not labels:
        return None
    label = max(labels, key=lambda box: box.y0)
    number_words = [
        word
        for word in words
        if word.bbox.y0 < name.bbox.y0
        and number.bbox.x0 < word.bbox.x1
        and word.bbox.x0 < name.bbox.x0
    ]
    return label, number_words


def _wrapped_point_heading(label: BBox, words: list[Word]) -> bool:
    """Проверяет слово «Калькуляции» из двух частей внутри графы номера."""
    ordered = sorted(words, key=lambda word: (word.bbox.y0, word.bbox.x0))
    for number, point, start, end in zip(
        ordered, ordered[1:], ordered[2:], ordered[3:], strict=False
    ):
        if (
            number.text.casefold() in {"номер", "№"}
            and point.text.casefold() in {"пункта", "п."}
            and start.text
            and end.text
            and (start.text + end.text).casefold() == "калькуляции"
            and start.bbox.y0 < label.y1
            and label.y0 < end.bbox.y1
            and 0 < end.bbox.y0 - start.bbox.y0 <= 2 * (start.bbox.y1 - start.bbox.y0)
        ):
            return True
    return False


def _blank_number_heading(columns: tuple[BBox, list[Word]] | None) -> bool:
    """Подтверждает пустую графу на уровне найденного «Наименования»."""
    if columns is None:
        return False
    label, words = columns
    return all(word.bbox.y1 <= label.y0 for word in words)
