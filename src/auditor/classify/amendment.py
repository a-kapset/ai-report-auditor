"""Дополнительное соглашение к договору: номер и калькуляция (задача 4.8).

Из допсоглашения система берёт только новую редакцию калькуляции. Остальные
страницы (изменения ТЗ, цены, вида документов) сегментов не получают и в
извлечение не идут. Калькуляция ищется так же, как в договоре: по странице
с «Приложение № N» и названием «Калькуляция». Какое из соглашений комплекта
заменяет калькуляцию договора, решает `classify.split` по номеру соглашения.
"""

import re

from auditor.classify import contract, params
from auditor.classify.text import norm, top_lines
from auditor.models import ParsedDocument, Segment

_TITLE = re.compile(r"^дополнительное соглашение( №)? ?(?P<number>\d+)")
_NAME_STEM = re.compile(r"соглашени|soglash|(^|[^а-яa-z])дс(?=[ №\d])")
_NAME_SIGN = re.compile(r"№ ?(\d+)")
# Отдельное число: не часть даты «01.02.2026» и не часть другого числа.
_NAME_NUMBER = re.compile(r"(?<![\d.])(\d+)(?![\d.])")


def calculation(doc: ParsedDocument) -> list[Segment]:
    """Сегменты калькуляции допсоглашения.

    Args:
        doc: Разобранное допсоглашение.

    Returns:
        Сегменты вида `calculation`; пустой список, если калькуляции
        в соглашении нет.
    """
    return [segment for segment in contract.split(doc) if segment.kind == "calculation"]


def number(doc: ParsedDocument) -> int | None:
    """Номер соглашения: по заголовку первой страницы, а без него по имени файла.

    Номер нужен, чтобы из нескольких соглашений выбрать последнее. В имени
    файла номер ищется после слова «соглашение»: сначала число после «№»,
    затем первое отдельное число, которое не входит в дату
    (`Dopolnitelnoe_soglashenie__1.pdf`, «Допсоглашение_10.pdf»,
    «Допсоглашение от 01.02.2026 № 3.pdf»).

    Args:
        doc: Разобранное допсоглашение.

    Returns:
        Номер соглашения или `None`, если его нет ни в заголовке, ни в имени.
    """
    if doc.pages:
        for line in top_lines(doc.pages[0], params.FILE_ZONE):
            match = _TITLE.match(norm(line.text))
            if match is not None:
                return int(match.group("number"))
    return _name_number(norm(doc.path.stem))


def _name_number(name: str) -> int | None:
    """Номер соглашения в нормализованном имени файла или `None`."""
    stem = _NAME_STEM.search(name)
    if stem is None:
        return None
    tail = name[stem.end() :]
    match = _NAME_SIGN.search(tail) or _NAME_NUMBER.search(tail)
    return int(match.group(1)) if match is not None else None
