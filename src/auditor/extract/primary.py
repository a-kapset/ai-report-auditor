"""Первичные документы, ссылки из назначения платежа и бухгалтерские справки."""

from typing import Literal

from pydantic import BaseModel, Field

from auditor import llm
from auditor.extract import headers, tables
from auditor.extract.headers import Cell, Source
from auditor.models import (
    DateRange,
    DocRef,
    LaborRow,
    LaborStatement,
    ParsedDocument,
    PrimaryDoc,
    PrimaryKind,
    Segment,
)

_SYSTEM = (
    headers.FIELD_RULES
    + """
Извлеки реквизиты одного подтверждающего документа. number, doc_date и amount относятся
к самому документу. amount это итог с налогом, currency по умолчанию RUB. Для платежа
counterparty и inn относятся к получателю. В purpose передай назначение платежа дословно.
Только по нему определи payment_kind: advance (аванс), salary (зарплата), tax (налог),
contributions (взносы), supplier (оплата поставщику) или other. Без назначения оставь null.
В periods перечисли только явно указанные периоды услуг, оплаты или табеля, каждый месяц
отдельно. Даты платежа и счёта сами по себе периодами не считаются. В refs запиши ссылки
на другие документы с их собственными номерами и датами. Не исправляй номера и даты."""
)
_LABOR = """
Для бухгалтерской справки верни каждую строку работ с line_ids, ставкой rate, часами hours
и суммой amount. Итоги не включай в rows. total_net без НДС, vat сумма НДС, total_gross с НДС."""


class _Reference(BaseModel):
    """Документ, упомянутый в первичке."""

    kind: PrimaryKind | None = None
    number: Cell | None = None
    doc_date: Cell | None = None


class _Primary(BaseModel):
    """Реквизиты одного документа до сверки с источником."""

    number: Cell | None = None
    doc_date: Cell | None = None
    amount: Cell | None = None
    currency: Literal["RUB", "CNY", "RMB"] = "RUB"
    counterparty: Cell | None = None
    inn: Cell | None = None
    purpose: Cell | None = None
    payment_kind: (
        Literal["advance", "salary", "tax", "contributions", "supplier", "other"] | None
    ) = None
    periods: list[Cell] = []
    refs: list[_Reference] = []


class _Row(BaseModel):
    """Строка справки со сквозными номерами строк источника."""

    line_ids: list[int] = Field(min_length=1)
    rate: Cell | None = None
    hours: Cell | None = None
    amount: Cell | None = None


class _Labor(_Primary):
    """Справка с отдельными строками и итогами."""

    rows: list[_Row] = []
    total_net: Cell | None = None
    vat: Cell | None = None
    total_gross: Cell | None = None


def _document(source: Source, answer: _Primary) -> PrimaryDoc:
    """Сверяет реквизиты и каждую ссылку в пределах одного сегмента.

    Args:
        source: Строки первички с периодом комплекта.
        answer: Ответ модели по этому документу.

    Returns:
        Первичный документ. Вид платежа сохраняется только при подтверждённом назначении.
    """
    s = source.segment
    key = f"{s.doc_id}:{s.page_from}"
    kind = s.primary_kind or "other"
    purpose = source.read(answer.purpose, str)
    amount = source.money(answer.amount)
    return PrimaryDoc(
        id=f"primary:{key}",
        doc_id=s.doc_id,
        page_from=s.page_from,
        page_to=s.page_to,
        evidence=None,
        kind=kind,
        number=source.number(answer.number),
        doc_date=source.day(answer.doc_date),
        amount=amount,
        currency=headers.currency(answer.currency, amount),
        counterparty=source.read(answer.counterparty, str),
        inn=source.number(answer.inn),
        periods=[source.interval(p) for p in answer.periods],
        purpose=purpose,
        payment_kind=answer.payment_kind
        if kind == "payment_order" and purpose.status == "grounded"
        else None,
        refs=[
            DocRef(
                id=f"docref:{key}.ref{i}",
                kind=ref.kind,
                number=source.number(ref.number),
                doc_date=source.day(ref.doc_date),
            )
            for i, ref in enumerate(answer.refs, 1)
        ],
    )


def _statement(source: Source, answer: _Labor, primary: PrimaryDoc) -> LaborStatement:
    """Сверяет ставки, часы и суммы только в строках соответствующей позиции.

    Args:
        source: Строки бухгалтерской справки.
        answer: Ответ со строками и итогами.
        primary: Первичный документ для связи со справкой.

    Returns:
        Справка с исходными значениями без пересчёта сумм.
    """
    reader = source.reader
    rows = [
        LaborRow(
            rate=reader.read(row.rate, row.line_ids, tables._decimal),
            hours=reader.read(row.hours, row.line_ids, tables._decimal),
            amount=reader.read(row.amount, row.line_ids, headers.parse_money),
        )
        for row in answer.rows
    ]
    return LaborStatement(
        id=f"labor:{primary.doc_id}:{primary.page_from}",
        primary_doc_id=primary.id,
        doc_id=primary.doc_id,
        page_from=primary.page_from,
        page_to=primary.page_to,
        evidence=primary.evidence,
        rows=rows,
        total_net=source.money(answer.total_net),
        vat=source.money(answer.vat, vat=True),
        total_gross=source.money(answer.total_gross),
    )


def extract(
    docs: dict[str, ParsedDocument], segments: list[Segment], *, period: DateRange | None
) -> tuple[list[PrimaryDoc], list[LaborStatement]]:
    """Запрашивает первичку одним пакетом, включая справки.

    Args:
        docs: Документы по идентификатору.
        segments: Сегменты классификатора.
        period: Контекст для дат без года.

    Returns:
        Первичные документы и привязанные к ним справки. Для непрочитанных
        сегментов сохраняются вид и страницы документа.
    """
    sources = [Source(docs[s.doc_id], [s], period) for s in segments if s.kind == "primary"]
    requests = []
    for source in sources:
        if not source.text:
            continue
        kind = source.segment.primary_kind or "other"
        labor = kind == "labor_statement"
        requests.append(
            source.request(
                _Labor if labor else _Primary, _SYSTEM + (_LABOR if labor else ""), "primary", kind
            )
        )
    replies = iter(llm.ask_all(requests) if requests else [])
    documents = []
    statements = []
    for source in sources:
        answer = next(replies) if source.text else _Primary()
        document = _document(source, answer)
        documents.append(document)
        if isinstance(answer, _Labor):
            statements.append(_statement(source, answer, document))
    return documents, statements
