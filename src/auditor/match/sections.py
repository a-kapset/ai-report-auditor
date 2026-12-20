"""Связывает разделы содержательного отчёта с позициями калькуляции."""

import re

from rapidfuzz.fuzz import ratio

from auditor.match._fields import canonical_number, grounded_value
from auditor.match._fin_ordinal import point_number
from auditor.match.rows import _HARD_TOKENS, _lemmatize
from auditor.models import Kit, Link, ReportSection, WorkItem

_TZ_REFERENCE = re.compile(
    r"\b(?:п\.|пп\.|пункт(?:а|у)?)\s*(\d+(?:\.\d+)*)\.?\s+ТЗ\b", re.IGNORECASE
)


def link_sections(kit: Kit, *, lexical_threshold: float) -> list[Link]:
    """Сопоставляет разделы с работами при подтверждённых пункте ТЗ и названии."""
    links = []
    for section in kit.sections:
        if link := _section_link(section, kit.work_items, lexical_threshold):
            links.append(link)
    return links


def _section_link(section: ReportSection, items: list[WorkItem], threshold: float) -> Link | None:
    """Использует явную ссылку на ТЗ либо однозначное лексическое соответствие."""
    number = point_number(canonical_number(section.tz_number, section))
    title = (grounded_value(section.title, section) or "").lower()
    if number is None or not title:
        return None
    tokens = sorted(_HARD_TOKENS.findall(title))
    source = _lemmatize(title)
    if not source:
        return None
    explicit = []
    candidates = []
    for item in items:
        name = (grounded_value(item.name, item) or "").lower()
        if not name or sorted(_HARD_TOKENS.findall(name)) != tokens:
            continue
        references = _work_tz_points(item)
        if references and references != {number}:
            continue
        score = ratio(source, _lemmatize(name))
        local_number = point_number(canonical_number(item.number, item))
        if score < threshold or (score < 100 and not references and local_number != number):
            continue
        (explicit if references else candidates).append((item.id, score))
    allowed = explicit or candidates
    if len(allowed) != 1:
        return None
    [(item_id, score)] = allowed
    return Link(
        kind="section_workitem",
        left_id=section.id,
        right_id=item_id,
        method="lexical",
        score=score / 100,
    )


def _work_tz_points(item: WorkItem) -> set[str]:
    """Извлекает явное обозначение пункта ТЗ из собственных оснований работы."""
    return {
        number
        for evidence in (item.evidence, item.name.evidence)
        if evidence is not None
        and evidence.doc_id == item.doc_id
        and item.page_from <= evidence.page <= item.page_to
        for number in _TZ_REFERENCE.findall(evidence.quote)
    }
