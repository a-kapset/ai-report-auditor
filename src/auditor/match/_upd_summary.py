"""Проверяет происхождение и налоговую базу кандидатов для сводного УПД."""

import re

from auditor.models import Kit, ParsedDocument, Segment

_CALC_GROSS = re.compile(r"\bкалькуляция\s+(?:стоимости\s+)?\(?с\s+(?:уч[её]том\s+)?ндс\b")
_CALC_NET = re.compile(
    r"\b(?:калькуляция|стоимость|сумма|итого)\s+(?:стоимости\s+)?\(?без\s+(?:уч[её]та\s+)?ндс\b"
)
_PRICE = r"\bцена\s+(?:настоящего\s+)?договора\b[^.!?;]{0,160}"
_PRICE_GROSS = re.compile(
    _PRICE + r"(?<!не )\b(?:включая|включает(?: в себя)?|с уч[её]том|в том числе)"
    r" (?:сумм[уы] )?ндс\b"
)
_PRICE_NET = re.compile(
    _PRICE + r"\b(?:(?:без (?:уч[её]та )?|не включает (?:в себя )?)(?:сумм[уы] )?ндс"
    r"|ндс (?:не (?:включ[её]н|входит|учт[её]н)|оплачивается отдельно))\b"
)


def single_upd_rows(kit: Kit) -> set[str]:
    """Выделяет единственные строки документов, подтверждённых сегментом УПД.

    Args:
        kit: Комплект со строками акта и УПД и их сегментами.

    Returns:
        ID строк, для которых структура документа допускает проверку комплекса.
    """
    result = set()
    for segment in kit.segments:
        if segment.kind != "upd":
            continue
        rows = [
            row
            for row in kit.act_rows
            if row.doc_id == segment.doc_id
            and row.page_from <= segment.page_to
            and row.page_to >= segment.page_from
        ]
        if len(rows) == 1:
            [row] = rows
            if segment.page_from <= row.page_from <= row.page_to <= segment.page_to:
                result.add(row.id)
    return result


def calculation_scope(kit: Kit) -> tuple[str, bool] | None:
    """Проверяет принадлежность позиций одной калькуляции и её базу НДС.

    Базу устанавливает заголовок калькуляции либо условие о цене договора
    из того же документа. Явное указание цены без НДС исключает поиск.

    Args:
        kit: Комплект с позициями, размеченными сегментами и исходным текстом.

    Returns:
        Заголовок калькуляции и признак включения НДС. Если единственную
        калькуляцию установить нельзя, возвращает None.
    """
    calculations = [segment for segment in kit.segments if segment.kind == "calculation"]
    if len(calculations) != 1 or not kit.work_items:
        return None
    [calculation] = calculations
    if any(
        item.doc_id != calculation.doc_id
        or not calculation.page_from <= item.page_from <= item.page_to <= calculation.page_to
        for item in kit.work_items
    ):
        return None
    docs = [doc for doc in kit.documents if doc.doc_id == calculation.doc_id]
    if len(docs) != 1:
        return None
    [document] = docs
    calc_text = _segment_text(document, calculation)
    if not calc_text:
        return None
    heading = _segment_text(document, calculation, before=_first_position(kit))
    contract_text = " ".join(
        _segment_text(document, segment)
        for segment in kit.segments
        if segment.doc_id == document.doc_id and segment.kind == "contract_body"
    )
    gross = bool(_CALC_GROSS.search(heading) or _PRICE_GROSS.search(contract_text)) and not (
        _CALC_NET.search(calc_text) or _PRICE_NET.search(contract_text)
    )
    return heading, gross


def _first_position(kit: Kit) -> tuple[int, int]:
    """Находит начало таблицы независимо от порядка извлечённых позиций.

    Args:
        kit: Комплект с позициями одной калькуляции.

    Returns:
        Страница и первая строка позиций. Без точной границы на первой
        странице работ заголовком считаются только предыдущие страницы.
    """
    page = min(item.page_from for item in kit.work_items)
    starts = []
    for item in kit.work_items:
        if item.page_from != page:
            continue
        ids = (
            line_id
            for source in (
                item.evidence,
                item.number.evidence,
                item.name.evidence,
                item.amount.evidence,
            )
            if source is not None and source.doc_id == item.doc_id and source.page == page
            for line_id in source.line_ids
        )
        starts.append(min(ids, default=0))
    return page, min(starts)


def _segment_text(
    document: ParsedDocument, segment: Segment, *, before: tuple[int, int] | None = None
) -> str:
    """Собирает текст строк сегмента для проверки заголовка или условия цены.

    Args:
        document: Разобранный документ с оригинальными строками.
        segment: Диапазон страниц в этом документе.
        before: Первая строка, которую уже нельзя включать в текст.

    Returns:
        Текст читаемых страниц в нижнем регистре с обычными пробелами.
    """
    return " ".join(
        word.lower()
        for page in document.pages
        if page.readable and segment.page_from <= page.number <= segment.page_to
        for line in page.lines
        if before is None or (page.number, line.id) < before
        for word in line.text.split()
    )
