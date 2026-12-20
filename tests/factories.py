"""Конструкторы сущностей для тестов с разумными значениями по умолчанию.

Все значения вымышленные. `make_kit` собирает согласованный комплект:
документы с текстовым слоем, сущности с основаниями на строки этих
документов, связи и одно изображение. Из него скрипт
`tests/fixtures/make_kits.py` пишет общие фикстуры `kit_min.json` и `kit_err.json`.

Отдельные конструкторы (`make_act_row`, `make_work_item` и другие) годятся
для тестов проверок: основания у них указывают на условный документ
`DOC_ID`, страница 1, цитата равна записи значения.
"""

import hashlib
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from auditor.config import Rules, load_rules
from auditor.models import (
    ActRow,
    BBox,
    Claim,
    DateRange,
    DocHeader,
    DocRef,
    Evidence,
    Figure,
    FinTableRow,
    ImageRef,
    Kit,
    KitMeta,
    LaborRow,
    LaborStatement,
    Line,
    Link,
    Page,
    ParsedDocument,
    PrimaryDoc,
    ReportSection,
    Segment,
    Sourced,
    Stamp,
    Word,
    WorkItem,
    kit_id_for,
)

DOC_ID = "00000001"
"""Условный документ для конструкторов отдельных сущностей."""

CONTRACT_NUMBER = "ФИКС-1/2026"
CONTRACT_DATE = date(2026, 9, 1)
PERIOD = DateRange(start=date(2026, 10, 1), end=date(2026, 10, 31))

ITEM_NAME = "Подготовка учебных материалов"
QTY = Decimal("2")
PRICE = Decimal("1500.00")
AMOUNT = QTY * PRICE


# --- Значения и основания ---


def money(value: Decimal) -> str:
    """Записывает сумму как в документе: «3 000,00»."""
    whole, fraction = f"{value:.2f}".split(".")
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    return f"{' '.join(groups)},{fraction}"


def day(value: date) -> str:
    """Записывает дату как в документе: «01.10.2026»."""
    return value.strftime("%d.%m.%Y")


def evidence(doc_id: str = DOC_ID, quote: str = "", page: int = 1, **fields: Any) -> Evidence:
    """Основание из текстового слоя условного документа."""
    return Evidence(doc_id=doc_id, page=page, quote=quote, channel="text", **fields)


def grounded(value: Any, raw: str | None = None, *, doc_id: str = DOC_ID) -> Sourced:
    """Значение с подтверждённой цитатой; цитата по умолчанию равна записи значения."""
    if raw is None:
        raw = money(value) if isinstance(value, Decimal) else str(value)
    return Sourced(value=value, raw=raw, evidence=evidence(doc_id, raw), status="grounded")


def ungrounded(raw: str, value: Any = None) -> Sourced:
    """Значение, которое модель вернула, но цитата для него не найдена."""
    return Sourced(value=value, raw=raw, evidence=None, status="ungrounded")


def absent() -> Sourced:
    """Значение, которого модель в прочитанном тексте не нашла."""
    return Sourced(value=None, raw=None, evidence=None, status="absent")


# --- Разобранный документ ---


def make_parsed_doc(
    lines: Sequence[str],
    *,
    name: str = "document.pdf",
    extra_pages: Sequence[Sequence[str]] = (),
    images: Sequence[Sequence[str]] = (),
) -> ParsedDocument:
    """Разобранный документ с текстовым слоем.

    Строки нумеруются сквозь документ; строки изображений продолжают тот же ряд.

    Args:
        lines: Строки первой страницы.
        name: Имя файла; от него и от текста зависят `sha256` и `doc_id`.
        extra_pages: Строки следующих страниц.
        images: Распознанные строки каждого изображения первой страницы.
    """
    # Хеш зависит от текста, как sha256 настоящего файла: другой текст даёт другой doc_id.
    content = "\n".join([name, *lines, *(t for page in extra_pages for t in page)])
    sha256 = hashlib.sha256(content.encode()).hexdigest()
    doc_id = sha256[:8]
    stem = Path(name).stem
    counter = iter(range(1, 10_000))
    pages = []
    for number, texts in enumerate([lines, *extra_pages], start=1):
        page_lines = [_line(next(counter), number, text, i, "text") for i, text in enumerate(texts)]
        page_images = []
        if number == 1:
            for index, image_lines in enumerate(images, start=1):
                y = 400 + 160 * (index - 1)
                bbox = BBox(x0=100, y0=y, x1=400, y1=y + 150)
                ocr = [
                    _line(next(counter), number, text, i, "ocr", top=y + 120)
                    for i, text in enumerate(image_lines)
                ]
                page_images.append(
                    ImageRef(
                        id=f"img:{doc_id}:{index}",
                        page=number,
                        bbox=bbox,
                        path=Path(f"{stem}-img{index}.png"),
                        phash=hashlib.sha256(f"{name}:{index}".encode()).hexdigest()[:16],
                        lines=ocr,
                    )
                )
        pages.append(
            Page(
                number=number,
                width=595.0,
                height=842.0,
                rotation=0,
                render_dpi=150,
                render_path=Path(f"{stem}-{number}.png"),
                has_text_layer=True,
                readable=True,
                lines=page_lines,
                images=page_images,
            )
        )
    return ParsedDocument(doc_id=doc_id, path=Path(name), sha256=sha256, pages=pages)


def _line(
    line_id: int,
    page: int,
    text: str,
    row: int,
    channel: Literal["text", "ocr"],
    top: float = 50,
) -> Line:
    """Строка с рамками строки и слов; слова идут слева направо по 6 пунктов на знак."""
    y0 = top + 14 * row
    words, x = [], 50.0
    for word in text.split():
        words.append(Word(text=word, bbox=BBox(x0=x, y0=y0, x1=x + 6 * len(word), y1=y0 + 10)))
        x += 6 * (len(word) + 1)
    bbox = BBox(x0=50, y0=y0, x1=max(x - 6, 51), y1=y0 + 10)
    return Line(id=line_id, page=page, text=text, bbox=bbox, channel=channel, words=words)


def found(doc: ParsedDocument, quote: str, page: int | None = None) -> Evidence:
    """Основание на первую строку документа, в которой стоит цитата.

    Args:
        doc: Документ.
        quote: Цитата.
        page: Искать только на этой странице; `None` означает весь документ.

    Raises:
        ValueError: Цитаты нет ни в одной строке.
    """
    for candidate in doc.pages:
        if page is not None and candidate.number != page:
            continue
        for line in candidate.lines:
            if quote in line.text:
                return Evidence(
                    doc_id=doc.doc_id,
                    page=candidate.number,
                    quote=quote,
                    bbox=line.bbox,
                    channel="text",
                    line_ids=[line.id],
                )
    raise ValueError(f"цитаты {quote!r} нет в документе {doc.path}")


def quoted(doc: ParsedDocument, value: Any, quote: str, page: int | None = None) -> Sourced:
    """Значение с основанием на строку документа, в которой стоит цитата."""
    return Sourced(value=value, raw=quote, evidence=found(doc, quote, page), status="grounded")


# --- Отдельные сущности ---


def make_work_item(number: str = "1", **fields: Any) -> WorkItem:
    """Строка калькуляции: по умолчанию 2 шт. по 1 500,00."""
    values: dict[str, Any] = {
        "id": f"work_item:{DOC_ID}:{number}",
        "doc_id": DOC_ID,
        "page_from": 1,
        "page_to": 1,
        "evidence": None,
        "number": grounded(number),
        "name": grounded(ITEM_NAME),
        "unit": grounded("шт."),
        "qty": grounded(QTY, "2"),
        "price": grounded(PRICE),
        "amount": grounded(AMOUNT),
    }
    return WorkItem(**(values | fields))


def make_act_row(number: str = "1", **fields: Any) -> ActRow:
    """Строка акта: план и факт совпадают с калькуляцией по умолчанию."""
    values: dict[str, Any] = {
        "id": f"act_row:{DOC_ID}:{number}",
        "doc_id": DOC_ID,
        "page_from": 1,
        "page_to": 1,
        "evidence": None,
        "number": grounded(number),
        "name": grounded(ITEM_NAME),
        "unit": grounded("шт."),
        "plan_qty": grounded(QTY, "2"),
        "plan_amount": grounded(AMOUNT),
        "fact_qty": grounded(QTY, "2"),
        "price": grounded(PRICE),
        "fact_amount": grounded(AMOUNT),
    }
    return ActRow(**(values | fields))


def make_header(kind: str = "act", total: Decimal = AMOUNT, **fields: Any) -> DocHeader:
    """Шапка документа с номером и датой договора и итогом `total`; прочие итоги absent."""
    values: dict[str, Any] = {
        "id": f"header:{DOC_ID}:{kind}",
        "doc_id": DOC_ID,
        "page_from": 1,
        "page_to": 1,
        "evidence": None,
        "kind": kind,
        "number": grounded("1"),
        "doc_date": grounded(date(2026, 10, 30), "30.10.2026"),
        "contract_number": grounded(CONTRACT_NUMBER),
        "contract_date": grounded(CONTRACT_DATE, day(CONTRACT_DATE)),
        "period": absent(),
        "fact_period": absent(),
        "plan_total": absent(),
        "fact_total": absent(),
        "subtotal": absent(),
        "deduction": absent(),
        "vat_rate": absent(),
        "vat": absent(),
        "total": grounded(total),
    }
    return DocHeader(**(values | fields))


# --- Комплект ---


def make_kit(*, invoice_total: Decimal = AMOUNT) -> Kit:
    """Согласованный комплект: по сущности каждого вида, связи и одно изображение.

    Args:
        invoice_total: Итог счёта; другое значение даёт расхождение итога акта и счёта.

    Returns:
        Комплект из пяти документов: договор, акт, счёт, содержательный отчёт
        и финансовый отчёт с платёжным поручением и бухгалтерской справкой.
    """
    item_row = f"1 {ITEM_NAME} шт. 2 {money(PRICE)} {money(AMOUNT)}"
    contract = make_parsed_doc(
        [
            f"ДОГОВОР № {CONTRACT_NUMBER} от {day(CONTRACT_DATE)}",
            "КАЛЬКУЛЯЦИЯ",
            item_row,
            f"Итого {money(AMOUNT)}",
        ],
        name="contract.pdf",
    )
    act = make_parsed_doc(
        [
            "АКТ № 5 от 30.10.2026",
            f"по договору № {CONTRACT_NUMBER} от {day(CONTRACT_DATE)}",
            f"Период оказания услуг: с {day(PERIOD.start)} по {day(PERIOD.end)}",
            f"1 {ITEM_NAME} шт. 2 {money(AMOUNT)} 2 {money(PRICE)} {money(AMOUNT)}",
            f"Итого {money(AMOUNT)} {money(AMOUNT)}",
        ],
        name="act.pdf",
    )
    invoice = make_parsed_doc(
        [
            f"СЧЁТ НА ОПЛАТУ № 9 от {day(PERIOD.end)}",
            f"Основание: договор № {CONTRACT_NUMBER} от {day(CONTRACT_DATE)}",
            f"1 {ITEM_NAME} 2 шт. {money(PRICE)} {money(AMOUNT)}",
            f"Всего к оплате: {money(invoice_total)}",
        ],
        name="invoice.pdf",
    )
    report = make_parsed_doc(
        [
            "СОДЕРЖАТЕЛЬНЫЙ ОТЧЁТ",
            f"Отчётный период: с {day(PERIOD.start)} по {day(PERIOD.end)}",
            f"1. {ITEM_NAME}",
            "Подготовлено 2 учебных материала.",
            "Рисунок 1. Учебный материал, 15.10.2026",
        ],
        name="content_report.pdf",
        images=[["15.10.2026 10:30"]],
    )
    fin = make_parsed_doc(
        [
            "ФИНАНСОВЫЙ ОТЧЁТ",
            f"Отчётный период: с {day(PERIOD.start)} по {day(PERIOD.end)}",
            f"1 {ITEM_NAME} шт. 2 2 {money(AMOUNT)} {money(AMOUNT)} {money(AMOUNT)} "
            "п/п № 41 от 20.10.2026; справка № 3 от 25.10.2026 2-3",
            f"Итого {money(AMOUNT)} {money(AMOUNT)} {money(AMOUNT)}",
        ],
        name="fin_report.pdf",
        extra_pages=[
            [
                "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 41",
                "20.10.2026",
                f"Сумма: {money(AMOUNT)}",
                "Получатель: ООО «Пример Печать», ИНН 0031415929",
                "Назначение платежа: Оплата печати учебных материалов за октябрь 2026.",
            ],
            [
                "СПРАВКА № 3 от 25.10.2026",
                f"Ставка {money(PRICE)} Часы 2 Сумма {money(AMOUNT)}",
                f"Итого без НДС {money(AMOUNT)}",
                "НДС 0,00",
                f"Итого с НДС {money(AMOUNT)}",
            ],
        ],
    )
    documents = [contract, act, invoice, report, fin]

    work_item = WorkItem(
        id=f"work_item:{contract.doc_id}:1",
        doc_id=contract.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(contract, item_row),
        number=quoted(contract, "1", f"1 {ITEM_NAME}"),
        name=quoted(contract, ITEM_NAME, ITEM_NAME),
        unit=quoted(contract, "шт.", "шт."),
        qty=quoted(contract, QTY, "шт. 2"),
        price=quoted(contract, PRICE, money(PRICE)),
        amount=quoted(contract, AMOUNT, f"{money(PRICE)} {money(AMOUNT)}"),
    )
    act_row = ActRow(
        id=f"act_row:{act.doc_id}:1",
        doc_id=act.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(act, ITEM_NAME),
        number=quoted(act, "1", f"1 {ITEM_NAME}"),
        name=quoted(act, ITEM_NAME, ITEM_NAME),
        unit=quoted(act, "шт.", "шт."),
        plan_qty=quoted(act, QTY, "шт. 2"),
        plan_amount=quoted(act, AMOUNT, f"шт. 2 {money(AMOUNT)}"),
        fact_qty=quoted(act, QTY, f"{money(AMOUNT)} 2"),
        price=quoted(act, PRICE, money(PRICE)),
        fact_amount=quoted(act, AMOUNT, f"{money(PRICE)} {money(AMOUNT)}"),
    )
    payment = PrimaryDoc(
        id=f"primary:{fin.doc_id}:1",
        doc_id=fin.doc_id,
        page_from=2,
        page_to=2,
        evidence=found(fin, "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 41"),
        kind="payment_order",
        number=quoted(fin, "41", "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 41"),
        doc_date=quoted(fin, date(2026, 10, 20), "20.10.2026", page=2),
        amount=quoted(fin, AMOUNT, f"Сумма: {money(AMOUNT)}"),
        counterparty=quoted(fin, "ООО «Пример Печать»", "ООО «Пример Печать»"),
        inn=quoted(fin, "0031415929", "ИНН 0031415929"),
        periods=[quoted(fin, PERIOD, "за октябрь 2026")],
        purpose=quoted(
            fin,
            "Оплата печати учебных материалов за октябрь 2026.",
            "Оплата печати учебных материалов за октябрь 2026.",
        ),
        payment_kind="supplier",
        refs=[],
    )
    labor_doc = PrimaryDoc(
        id=f"primary:{fin.doc_id}:2",
        doc_id=fin.doc_id,
        page_from=3,
        page_to=3,
        evidence=found(fin, "СПРАВКА № 3"),
        kind="labor_statement",
        number=quoted(fin, "3", "СПРАВКА № 3"),
        doc_date=quoted(fin, date(2026, 10, 25), "от 25.10.2026", page=3),
        amount=quoted(fin, AMOUNT, f"Итого с НДС {money(AMOUNT)}"),
        counterparty=absent(),
        inn=absent(),
        periods=[],
        purpose=absent(),
        payment_kind=None,
        refs=[],
    )
    labor = LaborStatement(
        id=f"labor:{fin.doc_id}:1",
        doc_id=fin.doc_id,
        page_from=3,
        page_to=3,
        evidence=labor_doc.evidence,
        primary_doc_id=labor_doc.id,
        rows=[
            LaborRow(
                rate=quoted(fin, PRICE, f"Ставка {money(PRICE)}"),
                hours=quoted(fin, QTY, "Часы 2"),
                amount=quoted(fin, AMOUNT, f"Часы 2 Сумма {money(AMOUNT)}"),
            )
        ],
        total_net=quoted(fin, AMOUNT, f"Итого без НДС {money(AMOUNT)}"),
        vat=quoted(fin, Decimal("0.00"), "НДС 0,00"),
        total_gross=quoted(fin, AMOUNT, f"Итого с НДС {money(AMOUNT)}"),
    )
    refs = [
        DocRef(
            id=f"docref:{fin.doc_id}:1",
            kind="payment_order",
            number=quoted(fin, "41", "п/п № 41"),
            doc_date=quoted(fin, date(2026, 10, 20), "п/п № 41 от 20.10.2026"),
        ),
        DocRef(
            id=f"docref:{fin.doc_id}:2",
            kind="labor_statement",
            number=quoted(fin, "3", "справка № 3"),
            doc_date=quoted(fin, date(2026, 10, 25), "справка № 3 от 25.10.2026"),
        ),
    ]
    fin_row = FinTableRow(
        id=f"fin_row:{fin.doc_id}:1",
        doc_id=fin.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(fin, f"1 {ITEM_NAME}"),
        number=quoted(fin, "1", f"1 {ITEM_NAME}"),
        name=quoted(fin, ITEM_NAME, ITEM_NAME),
        unit=quoted(fin, "шт.", "шт."),
        qty_plan=quoted(fin, QTY, "шт. 2"),
        qty_fact=quoted(fin, QTY, "шт. 2 2"),
        plan_amount=quoted(fin, AMOUNT, f"2 2 {money(AMOUNT)}"),
        fact_amount=quoted(fin, AMOUNT, f"{money(AMOUNT)} {money(AMOUNT)}"),
        accepted_amount=quoted(fin, AMOUNT, f"{money(AMOUNT)} п/п"),
        doc_refs=refs,
        pages=[2, 3],
        pages_raw=quoted(fin, "2-3", "2-3"),
    )
    image = report.pages[0].images[0]
    figure = Figure(
        id=f"figure:{report.doc_id}:1",
        doc_id=report.doc_id,
        page_from=1,
        page_to=1,
        evidence=Evidence(doc_id=report.doc_id, page=1, quote="", bbox=image.bbox, channel="vlm"),
        image_id=image.id,
        caption=quoted(report, "Учебный материал, 15.10.2026", "Учебный материал, 15.10.2026"),
        stamps=[
            Stamp(
                kind="date",
                value=date(2026, 10, 15),
                raw="15.10.2026",
                evidence=Evidence(
                    doc_id=report.doc_id,
                    page=1,
                    quote="15.10.2026 10:30",
                    bbox=image.lines[0].bbox,
                    channel="ocr",
                    line_ids=[image.lines[0].id],
                ),
                parse_ok=True,
                channels_agree=True,
            )
        ],
    )
    section = ReportSection(
        id=f"section:{report.doc_id}:1",
        doc_id=report.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(report, f"1. {ITEM_NAME}"),
        tz_number=quoted(report, "1", f"1. {ITEM_NAME}"),
        title=quoted(report, ITEM_NAME, ITEM_NAME),
        claims=[
            Claim(quantity=quoted(report, QTY, "Подготовлено 2"), subject="учебных материалов")
        ],
        period_mentions=[],
        figure_ids=[figure.id],
    )

    def header(
        doc: ParsedDocument,
        kind: Literal["act", "invoice", "fin_report"],
        number: str,
        total: Decimal,
        total_quote: str,
    ) -> DocHeader:
        document_date = PERIOD.end if kind == "invoice" else date(2026, 10, 30)
        return DocHeader(
            id=f"header:{doc.doc_id}:{kind}",
            doc_id=doc.doc_id,
            page_from=1,
            page_to=doc.pages[-1].number,
            evidence=None,
            kind=kind,
            number=quoted(doc, number, f"№ {number}") if kind != "fin_report" else absent(),
            doc_date=(
                quoted(doc, document_date, f"от {day(document_date)}")
                if kind != "fin_report"
                else absent()
            ),
            contract_number=(
                quoted(doc, CONTRACT_NUMBER, CONTRACT_NUMBER) if kind != "fin_report" else absent()
            ),
            contract_date=(
                quoted(doc, CONTRACT_DATE, day(CONTRACT_DATE)) if kind != "fin_report" else absent()
            ),
            period=(
                quoted(doc, PERIOD, f"с {day(PERIOD.start)} по {day(PERIOD.end)}")
                if kind == "fin_report"
                else absent()
            ),
            fact_period=(
                quoted(doc, PERIOD, f"с {day(PERIOD.start)} по {day(PERIOD.end)}")
                if kind == "act"
                else absent()
            ),
            plan_total=quoted(doc, AMOUNT, f"Итого {money(AMOUNT)}") if kind == "act" else absent(),
            fact_total=(
                quoted(doc, AMOUNT, f"Итого {money(AMOUNT)}") if kind == "fin_report" else absent()
            ),
            subtotal=absent(),
            deduction=absent(),
            vat_rate=absent(),
            vat=absent(),
            total=quoted(doc, total, total_quote),
        )

    headers = [
        header(act, "act", "5", AMOUNT, f"{money(AMOUNT)} {money(AMOUNT)}"),
        header(invoice, "invoice", "9", invoice_total, f"Всего к оплате: {money(invoice_total)}"),
        header(
            fin, "fin_report", "", AMOUNT, f"Итого {money(AMOUNT)} {money(AMOUNT)} {money(AMOUNT)}"
        ),
    ]
    segments = [
        Segment(
            doc_id=contract.doc_id, kind="contract_body", primary_kind=None, page_from=1, page_to=1
        ),
        Segment(
            doc_id=contract.doc_id, kind="calculation", primary_kind=None, page_from=1, page_to=1
        ),
        Segment(doc_id=act.doc_id, kind="act", primary_kind=None, page_from=1, page_to=1),
        Segment(doc_id=invoice.doc_id, kind="invoice", primary_kind=None, page_from=1, page_to=1),
        Segment(
            doc_id=report.doc_id, kind="content_report", primary_kind=None, page_from=1, page_to=1
        ),
        Segment(doc_id=fin.doc_id, kind="fin_table", primary_kind=None, page_from=1, page_to=1),
        Segment(
            doc_id=fin.doc_id, kind="primary", primary_kind="payment_order", page_from=2, page_to=2
        ),
        Segment(
            doc_id=fin.doc_id,
            kind="primary",
            primary_kind="labor_statement",
            page_from=3,
            page_to=3,
        ),
    ]
    links = [
        Link(
            kind="calc_act", left_id=work_item.id, right_id=act_row.id, method="number", score=1.0
        ),
        Link(
            kind="calc_fin", left_id=work_item.id, right_id=fin_row.id, method="number", score=1.0
        ),
        Link(
            kind="docref_primary",
            left_id=refs[0].id,
            right_id=payment.id,
            method="number",
            score=1.0,
        ),
        Link(
            kind="docref_primary",
            left_id=refs[1].id,
            right_id=labor_doc.id,
            method="number",
            score=1.0,
        ),
        Link(
            kind="section_workitem",
            left_id=section.id,
            right_id=work_item.id,
            method="lexical",
            score=0.9,
        ),
    ]
    return Kit(
        kit_id=kit_id_for(doc.doc_id for doc in documents),
        documents=documents,
        segments=segments,
        meta=KitMeta(
            period=quoted(act, PERIOD, f"с {day(PERIOD.start)} по {day(PERIOD.end)}"),
            regulation_edition="new",
            event_window=None,
        ),
        headers=headers,
        work_items=[work_item],
        act_rows=[act_row],
        fin_rows=[fin_row],
        primary_docs=[payment, labor_doc],
        labor_statements=[labor],
        sections=[section],
        figures=[figure],
        links=links,
    )


def rules_silent() -> Rules:
    """Настройки до калибровки 8.6: все проверки в silent (tests/fixtures/rules_silent.yaml)."""
    return load_rules(Path(__file__).parent / "fixtures" / "rules_silent.yaml")
