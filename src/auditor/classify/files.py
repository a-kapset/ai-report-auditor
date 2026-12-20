"""Тип файла комплекта: правила по первой странице, имя файла, модель.

Правила смотрят верхнюю часть первой страницы и берут самую верхнюю строку
с названием документа. Если на странице нет текста (скан до распознавания)
или название не найдено, решает имя файла. Файлы, которые не решились
ни так, ни так, уходят модели одним пакетом запросов.
"""

import re
from typing import Literal

from pydantic import BaseModel

from auditor import llm
from auditor.classify import params
from auditor.classify.text import first_match, norm, top_lines
from auditor.models import ParsedDocument

FileKind = Literal["contract", "amendment", "act", "upd", "invoice", "content_report", "fin_report"]
"""Тип файла комплекта."""

_TITLE_RULES: list[tuple[FileKind, re.Pattern[str]]] = [
    ("amendment", re.compile(r"^дополнительное соглашение\b")),
    ("upd", re.compile(r"универсальный передаточный документ|^упд\b")),
    ("content_report", re.compile(r"^содержательный отчет\b")),
    ("fin_report", re.compile(r"^финансовый отчет$|^финансовый отчет по\b")),
    ("act", re.compile(r"^акт$|^акт сдачи-приемки\b|^акт (оказанных услуг|выполненных работ)\b")),
    ("invoice", re.compile(r"^сч[её]т на оплату\b|^сч[её]т № ?\S+ от\b")),
    ("contract", re.compile(r"^договор( № ?[^ ]+)?$")),
]

# Имя файла проверяется по порядку: «Счет-фактура и УПД» это УПД, а не счёт,
# «Допсоглашение к договору» это допсоглашение, а «Договор с допсоглашением» договор.
_NAME_RULES: list[tuple[FileKind, re.Pattern[str]]] = [
    ("contract", re.compile(r"^договор([^а-я]|$)")),
    (
        "amendment",
        re.compile(r"доп(олнительное)?[._ ]*соглашени|(^|[^а-яa-z])дс ?№? ?\d|dop\w*soglash"),
    ),
    ("upd", re.compile(r"(^|[^а-я])упд([^а-я]|$)")),
    ("content_report", re.compile(r"содержательн")),
    ("fin_report", re.compile(r"финансов")),
    ("act", re.compile(r"(^|[^а-я])акт([^а-я]|$)")),
    ("invoice", re.compile(r"(^|[^а-я])сч[её]т([^а-я]|$)")),
    ("contract", re.compile(r"(^|[^а-я])договор([^а-я]|$)")),
]

_SYSTEM = (
    "Ты определяешь тип документа из отчётного комплекта подрядчика. "
    "Типы: contract (договор с приложениями), "
    "amendment (дополнительное соглашение к договору), act (акт сдачи-приёмки оказанных услуг), "
    "upd (универсальный передаточный документ), invoice (счёт на оплату), "
    "content_report (содержательный отчёт о выполненных работах), "
    "fin_report (финансовый отчёт о затратах с копиями первичных документов), "
    "unknown (ничего из перечисленного). Отвечай только по тексту или изображению "
    "первой страницы."
)


class FileKindAnswer(BaseModel):
    """Ответ модели о типе файла."""

    kind: FileKind | Literal["unknown"]


def by_rules(doc: ParsedDocument) -> FileKind | None:
    """Тип файла по названию на первой странице, а без него по имени файла.

    Args:
        doc: Разобранный документ.

    Returns:
        Тип файла или `None`, если правила не решили.
    """
    if doc.pages:
        page = doc.pages[0]
        kind = first_match(top_lines(page, params.FILE_ZONE), _TITLE_RULES)
        if kind is not None:
            return kind
    name = norm(doc.path.stem)
    for kind, pattern in _NAME_RULES:
        if pattern.search(name):
            return kind
    return None


def by_model(docs: list[ParsedDocument]) -> list[FileKind | None]:
    """Спрашивает модель о типе файлов, которые не решили правила.

    Модель получает имя файла и первые строки первой страницы, а если строк нет,
    изображение первой страницы. Все запросы уходят одним вызовом `llm.ask_all`.

    Args:
        docs: Документы без типа.

    Returns:
        Типы в порядке документов; `None`, если модель ответила `unknown`.
    """
    if not docs:
        return []
    requests = [_request(doc) for doc in docs]
    answers: list[FileKindAnswer] = llm.ask_all(requests)
    return [None if a.kind == "unknown" else a.kind for a in answers]


def _request(doc: ParsedDocument) -> llm.Request:
    """Запрос к модели о типе одного файла."""
    page = doc.pages[0] if doc.pages else None
    lines = [line.text for line in page.lines[: params.MODEL_LINES]] if page else []
    user = f"Имя файла: {doc.path.name}\nПервая страница:\n" + (
        "\n".join(lines) if lines else "(текста нет, см. изображение)"
    )
    images = [page.render_path] if page is not None and not lines else []
    return llm.Request(
        schema=FileKindAnswer,
        system=_SYSTEM,
        user=user,
        images=images,
        tag=f"classify:file:{doc.doc_id}",
    )
