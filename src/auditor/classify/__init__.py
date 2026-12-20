"""Стадия 2: классификация документов и сегментов комплекта.

`split` определяет тип каждого файла (правила по первой странице, имя файла,
модель как запасной вариант) и режет файл на части одного назначения:
договор на текст, ТЗ, калькуляцию, регламент и форму акта, финансовый отчёт
на титул, таблицу и документы первички. Акт, УПД, счёт и содержательный
отчёт дают по одному сегменту на весь файл. Из дополнительного соглашения
берётся только калькуляция: она заменяет калькуляцию договора. `regulation_edition` определяет
редакцию регламента по сегменту `regulation`; её вызывает `extract.run`.
"""

import logging

from auditor.classify import amendment, contract, files, fin_report
from auditor.classify.edition import regulation_edition
from auditor.classify.files import FileKind
from auditor.models import ParsedDocument, Segment, SegmentKind

__all__ = ["regulation_edition", "split"]

_log = logging.getLogger(__name__)

_WHOLE: dict[FileKind, SegmentKind] = {
    "act": "act",
    "upd": "upd",
    "invoice": "invoice",
    "content_report": "content_report",
}


def split(docs: list[ParsedDocument]) -> list[Segment]:
    """Режет документы комплекта на сегменты.

    Сегменты идут в порядке документов и страниц и покрывают каждую страницу
    ровно один раз, кроме страниц допсоглашений. У допсоглашения сегменты
    получает только калькуляция. Если калькуляция есть хотя бы в одном
    соглашении, в сегменты идёт калькуляция соглашения с наибольшим номером,
    а калькуляции договора и других соглашений отбрасываются. Модель
    вызывается одним пакетом и только для файлов, тип которых не решили
    правила и имя файла.

    Args:
        docs: Разобранные документы комплекта.

    Returns:
        Сегменты всех документов. Файл, тип которого не определила и модель,
        сегментов не получает.
    """
    kinds: list[FileKind | None] = [files.by_rules(doc) for doc in docs]
    unresolved = [i for i, kind in enumerate(kinds) if kind is None]
    for index, kind in zip(unresolved, files.by_model([docs[i] for i in unresolved]), strict=True):
        kinds[index] = kind
    latest = _latest_calculation(docs, kinds)
    segments: list[Segment] = []
    for doc, kind in zip(docs, kinds, strict=True):
        if kind is None:
            _log.warning("Тип файла %s не определён, файл пропущен", doc.path.name)
        elif not doc.pages:
            continue
        elif kind == "amendment":
            if latest is not None and latest.doc_id == doc.doc_id:
                segments.extend(amendment.calculation(doc))
        elif kind == "contract":
            parts = contract.split(doc)
            if latest is not None:
                parts = [part for part in parts if part.kind != "calculation"]
            segments.extend(parts)
        elif kind == "fin_report":
            segments.extend(fin_report.split(doc))
        else:
            segments.append(
                Segment(
                    doc_id=doc.doc_id,
                    kind=_WHOLE[kind],
                    primary_kind=None,
                    page_from=1,
                    page_to=len(doc.pages),
                )
            )
    return segments


def _latest_calculation(
    docs: list[ParsedDocument], kinds: list[FileKind | None]
) -> ParsedDocument | None:
    """Допсоглашение, калькуляция которого заменяет калькуляцию договора.

    Берётся соглашение с наибольшим номером среди тех, где калькуляция есть.
    Соглашение без номера считается раньше пронумерованных; при равных номерах
    побеждает файл, который идёт раньше.

    Args:
        docs: Разобранные документы комплекта.
        kinds: Типы файлов в том же порядке.

    Returns:
        Допсоглашение или `None`, если калькуляции нет ни в одном соглашении.
    """
    candidates = [
        doc
        for doc, kind in zip(docs, kinds, strict=True)
        if kind == "amendment" and amendment.calculation(doc)
    ]
    if not candidates:
        return None
    latest = max(candidates, key=lambda doc: _number_key(amendment.number(doc)))
    _log.info("Калькуляция взята из допсоглашения %s", latest.path.name)
    return latest


def _number_key(number: int | None) -> int:
    """Ключ сравнения номеров соглашений: без номера меньше любого номера."""
    return -1 if number is None else number
