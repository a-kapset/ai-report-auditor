"""Разрезка финансового отчёта на титул, финансовую таблицу и документы первички.

Первая страница и следующая за ней страница «Содержание» это титул. Страницы
с шапкой финансовой таблицы это таблица. Всё дальше это первичка: страница
с заголовком документа в верхней части начинает новый документ, страница без
заголовка продолжает предыдущий (вторая страница табеля, лист перевода, скан
без текста). Документ с заголовком вне словаря и документ, у первой страницы
которого заголовка нет вовсе, получают вид `other`. На сканах заголовок ищется
в строках распознавания: каналы `text` и `ocr` правила не различают.
"""

import re

from auditor.classify import params
from auditor.classify.text import first_match, norm, top_lines
from auditor.models import Line, Page, ParsedDocument, PrimaryKind, Segment, SegmentKind

_CONTENTS = re.compile(r"^содержание$")
_TABLE = re.compile(r"^финансовый отчет о произведенных\b|^калькуляция \(смета")

# Строка с заголовком документа начинается с его названия; перед ним может стоять
# номер раздела приложения («3. Счет № …»). Для счетов нужен номер после «№»:
# в строке таблицы счёта-фактуры «Счет-оферта №» стоит без номера.
_N = r"^(\d+\. ?)?"
_PRIMARY_RULES: list[tuple[PrimaryKind, re.Pattern[str]]] = [
    ("offer", re.compile(_N + r"сч[её]т[- ]оферта № ?[^ ]+")),
    ("vat_invoice", re.compile(_N + r"(универсальный передаточный документ|упд\b)")),
    ("vat_invoice", re.compile(_N + r"сч[её]т-фактура № ?[^ ]+")),
    ("invoice", re.compile(_N + r"(сч[её]т на оплату\b|сч[её]т № ?[^ ]+|invoice\b)")),
    ("payment_order", re.compile(_N + r"(плат[её]жное поручение|поручение на перевод)\b")),
    ("timesheet", re.compile(r"форма № ?т-13\b|" + _N + r"(т-13\b|табель\b)")),
    ("labor_statement", re.compile(_N + r"бухгалтерская справка\b")),
    ("other", re.compile(_N + r"акт сверки\b")),
    ("act", re.compile(_N + r"акт\b")),
    ("fx_rate", re.compile(r"официальные курсы валют")),
    (
        "letter",
        re.compile(_N + r"((пояснительное|гарантийное|информационное) )?письмо\b|^исх\. ?№"),
    ),
    ("other", re.compile(_N + r"(договор №|лицензия\b|приложение (№ ?)?\d+ к договору\b)")),
    ("other", re.compile(_N + r"(уведомление|доверенность)\b")),
]


# Заголовок документа, которого нет в словаре: строка прописными из двух слов
# и длиннее («ТОВАРНАЯ НАКЛАДНАЯ № 5») или название с номером и датой
# («Справка № 3 от 01.05.2026»). Ищется только в первых строках верхней зоны.
_CAPS_WORD = re.compile(r"[А-ЯЁ]{4,}")
_NUMBERED = re.compile(_N + r"(?!(к|по|в|на|о|об|от|и|с|за) )[а-я][а-я -]{2,40} № ?[^ ]+ от\b")


def _unknown_title(lines: list[Line]) -> bool:
    """Есть ли в первых строках верхней зоны заголовок документа вне словаря.

    Args:
        lines: Строки верхней зоны в порядке чтения.

    Returns:
        `True`, если одна из первых `params.TITLE_LINES` строк похожа на заголовок.
    """
    for line in lines[: params.TITLE_LINES]:
        letters = [c for c in line.text if c.isalpha()]
        caps = bool(letters) and all(c.isupper() for c in letters)
        if caps and len(_CAPS_WORD.findall(line.text)) >= 2:
            return True
        if _NUMBERED.search(norm(line.text)):
            return True
    return False


def split(doc: ParsedDocument) -> list[Segment]:
    """Режет финансовый отчёт на титул, таблицу и документы первички.

    Args:
        doc: Разобранный финансовый отчёт.

    Returns:
        Сегменты по порядку страниц. Первичка даёт по сегменту `primary`
        на документ с его видом в `primary_kind`.
    """
    segments: list[Segment] = []
    stage = "title"
    for page in doc.pages:
        lines = top_lines(page, params.PRIMARY_ZONE)
        texts = [norm(line.text) for line in lines]
        if page.number == 1 and not any(_TABLE.search(t) for t in texts):
            _add(segments, doc.doc_id, "fin_title", None, page)
            continue
        if stage == "title" and any(_CONTENTS.search(t) for t in texts):
            _add(segments, doc.doc_id, "fin_title", None, page)
            continue
        if stage in ("title", "table") and any(_TABLE.search(t) for t in texts):
            stage = "table"
            _add(segments, doc.doc_id, "fin_table", None, page)
            continue
        stage = "primary"
        kind = first_match(lines, _PRIMARY_RULES)
        if kind is None and _unknown_title(lines):
            kind = "other"
        last = segments[-1] if segments else None
        if kind is None and last is not None and last.kind == "primary":
            last.page_to = page.number
        else:
            _new(segments, doc.doc_id, "primary", kind or "other", page)
    return segments


def _add(
    segments: list[Segment], doc_id: str, kind: SegmentKind, primary: PrimaryKind | None, page: Page
) -> None:
    """Продлевает последний сегмент того же вида или начинает новый."""
    last = segments[-1] if segments else None
    if last is not None and last.kind == kind and last.primary_kind == primary:
        last.page_to = page.number
    else:
        _new(segments, doc_id, kind, primary, page)


def _new(
    segments: list[Segment], doc_id: str, kind: SegmentKind, primary: PrimaryKind | None, page: Page
) -> None:
    """Начинает новый сегмент с этой страницы."""
    segments.append(
        Segment.model_validate(
            {
                "doc_id": doc_id,
                "kind": kind,
                "primary_kind": primary,
                "page_from": page.number,
                "page_to": page.number,
            }
        )
    )
