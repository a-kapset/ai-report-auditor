"""Сборка комплекта из сегментов в порядке раздела 5 архитектуры."""

from auditor import classify
from auditor.extract import figures, headers, primary, report, tables
from auditor.models import Kit, KitMeta, ParsedDocument, Segment, kit_id_for


def run(docs: list[ParsedDocument], segments: list[Segment]) -> Kit:
    """Извлекает данные комплекта и привязывает иллюстрации к разделам отчёта.

    Args:
        docs: Разобранные документы комплекта.
        segments: Результат классификации со сквозными номерами страниц в каждом файле.

    Returns:
        Комплект с периодом, редакцией регламента и сроком мероприятия.
        Список связей остаётся пустым до этапа сопоставления.

    Raises:
        ValueError: Сегмент не принадлежит документу или выходит за его границы.
        llm.LLMError: Не удалось получить ответ модели по схеме.
    """
    by_id = {doc.doc_id: doc for doc in docs}
    for s in segments:
        if s.doc_id not in by_id or not 1 <= s.page_from <= s.page_to <= len(by_id[s.doc_id].pages):
            raise ValueError("Сегмент вне страниц документов комплекта")
    records, kit_period = headers.extract(by_id, segments)
    period = kit_period.value
    kit = Kit(
        kit_id=kit_id_for(doc.doc_id for doc in docs),
        documents=docs,
        segments=segments,
        meta=KitMeta(
            period=kit_period,
            regulation_edition=classify.regulation_edition(docs, segments),
            event_window=None,
        ),
        headers=records,
        work_items=[],
        act_rows=[],
        fin_rows=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )
    for s in segments:
        if s.kind not in ("calculation", "act", "upd", "fin_table"):
            continue
        doc = by_id[s.doc_id]
        if not any(p.lines for p in doc.pages if s.page_from <= p.number <= s.page_to):
            continue
        kind = "fin_report" if s.kind == "fin_table" else s.kind
        index = next(
            (
                i
                for i, h in enumerate(kit.headers)
                if h.doc_id == s.doc_id
                and h.kind == kind
                and h.page_from <= s.page_from <= s.page_to <= h.page_to
            ),
            None,
        )
        result = tables.extract(
            doc, s, header=kit.headers[index] if index is not None else None, period=period
        )
        kit.work_items.extend(result.work_items)
        kit.act_rows.extend(result.act_rows)
        kit.fin_rows.extend(result.fin_rows)
        if result.header is not None and index is not None:
            kit.headers[index] = result.header

    kit.primary_docs, kit.labor_statements = primary.extract(by_id, segments, period=period)
    reports = [s for s in segments if s.kind == "content_report"]
    for s in reports:
        doc = by_id[s.doc_id]
        if any(p.lines for p in doc.pages if s.page_from <= p.number <= s.page_to):
            kit.sections.extend(report.extract(doc, s, period=period))
    for s in reports:
        kit.figures.extend(figures.extract(by_id[s.doc_id], s, period=period))
    for section in kit.sections:
        section.figure_ids = [
            f.id
            for f in kit.figures
            if f.doc_id == section.doc_id and section.page_from <= f.page_from <= section.page_to
        ]
    for s in segments:
        if s.kind == "tz":
            kit.meta.event_window = figures.event_window(by_id[s.doc_id], s, period=period)
            if kit.meta.event_window is not None:
                break
    return kit
