"""Разрезка договора на текст, ТЗ, калькуляцию, регламент и форму акта.

Приложение начинается со страницы, вверху которой стоит отдельной строкой
«Приложение № N», а за ней «к Договору». Вид приложения определяется по его
названию в следующих строках. Приложение к техническому заданию
(«к Техническому заданию») и приложение с неизвестным названием продолжают
предыдущую часть: так ТЗ с приложениями остаётся одним сегментом.
"""

import re

from auditor.classify import params
from auditor.classify.text import norm, top_lines
from auditor.models import Line, ParsedDocument, Segment, SegmentKind

_APPENDIX = re.compile(r"^приложение( №)? ?\d+(?P<rest>.*)$")
_TO_TZ = re.compile(r"^к (техническому заданию|тз)\b")

_TITLES: list[tuple[SegmentKind, re.Pattern[str]]] = [
    ("tz", re.compile(r"техническое задание")),
    ("calculation", re.compile(r"^(калькуляция|смета|спецификация)\b")),
    ("regulation", re.compile(r"регламент подготовки отчетной документации")),
    ("act_form", re.compile(r"^акт\b|^форма акта\b")),
]


def split(doc: ParsedDocument) -> list[Segment]:
    """Режет договор на части по страницам приложений.

    Args:
        doc: Разобранный договор.

    Returns:
        Сегменты по порядку страниц; страницы до первого приложения
        получают вид `contract_body`.
    """
    kinds: list[SegmentKind] = []
    current: SegmentKind = "contract_body"
    for page in doc.pages:
        started = _appendix_kind(top_lines(page, params.APPENDIX_ZONE))
        if started is not None:
            current = started
        kinds.append(current)
    return _runs(doc.doc_id, kinds)


def _appendix_kind(lines: list[Line]) -> SegmentKind | None:
    """Вид приложения, которое начинается на странице, или `None`.

    Args:
        lines: Строки верхней зоны страницы в порядке чтения.

    Returns:
        Вид по названию приложения к договору; `None`, если приложение
        здесь не начинается, относится к ТЗ или его название не распознано.
    """
    texts = [norm(line.text) for line in lines]
    for index, text in enumerate(texts):
        match = _APPENDIX.match(text)
        if match is None:
            continue
        rest = match.group("rest").strip()
        if rest and not rest.startswith("к "):
            # Перечень приложений в тексте: «Приложение № 1 – «Техническое задание»;».
            continue
        following = texts[index + 1 : index + 1 + params.APPENDIX_TITLE_LINES]
        addressee = rest or (following[0] if following else "")
        if _TO_TZ.match(addressee):
            return None
        for title in following:
            for kind, pattern in _TITLES:
                if pattern.search(title):
                    return kind
        return None
    return None


def _runs(doc_id: str, kinds: list[SegmentKind]) -> list[Segment]:
    """Склеивает подряд идущие страницы одного вида в сегменты."""
    segments: list[Segment] = []
    for number, kind in enumerate(kinds, start=1):
        if segments and segments[-1].kind == kind:
            segments[-1].page_to = number
        else:
            segments.append(
                Segment(
                    doc_id=doc_id, kind=kind, primary_kind=None, page_from=number, page_to=number
                )
            )
    return segments
