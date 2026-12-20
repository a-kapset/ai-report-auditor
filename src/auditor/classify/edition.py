"""Редакция регламента по тексту приложения к договору.

Редакций две, и пункты 4.7, 5.7 и 6.9 в них означают разное (разбор
договора 2, раздел 1.6). Каждый признак голосует за свою редакцию: в старой
п. 4.7 требует иллюстрировать услуги, п. 5.7 говорит о переводе документов,
п. 6.9 о гранях объекта; в новой п. 4.7 и 5.7 требуют читаемости, п. 6.9
говорит о скриншотах, а в составе документов есть УПД. Ответ даётся, только
если все найденные признаки за одну редакцию.
"""

import re
from typing import Literal

from auditor.classify.text import norm
from auditor.models import ParsedDocument, Segment

Edition = Literal["old", "new"]
"""Редакция регламента."""

_SIGNS: list[tuple[Edition, re.Pattern[str]]] = [
    ("old", re.compile(r"(?<![\d.])4\.7\. [^.]*иллюстрир")),
    ("old", re.compile(r"(?<![\d.])5\.7\. [^.]*иностранном языке")),
    ("old", re.compile(r"(?<![\d.])6\.9\. [^.]*гран")),
    ("new", re.compile(r"(?<![\d.])4\.7\. [^.]*надлежащего качества и читаемы")),
    ("new", re.compile(r"(?<![\d.])5\.7\. [^.]*читаемы, подписаны")),
    ("new", re.compile(r"(?<![\d.])6\.9\. [^.]*скриншот")),
    ("new", re.compile(r"\bупд\b")),
]


def regulation_edition(docs: list[ParsedDocument], segments: list[Segment]) -> Edition | None:
    """Редакция регламента из приложения к договору.

    Текст всех сегментов `regulation` склеивается в одну строку, поэтому
    фраза, перенесённая на другую строку PDF, находится.

    Args:
        docs: Разобранные документы комплекта.
        segments: Сегменты из `classify.split`.

    Returns:
        `"old"` или `"new"`, если все найденные признаки за одну редакцию;
        `None`, если сегмента регламента нет, признаков нет или они
        противоречат друг другу.
    """
    by_id = {doc.doc_id: doc for doc in docs}
    texts: list[str] = []
    for segment in segments:
        doc = by_id.get(segment.doc_id)
        if segment.kind != "regulation" or doc is None:
            continue
        for page in doc.pages[segment.page_from - 1 : segment.page_to]:
            texts.extend(line.text for line in page.lines)
    text = norm(" ".join(texts))
    votes = {edition for edition, pattern in _SIGNS if pattern.search(text)}
    return votes.pop() if len(votes) == 1 else None
