"""HTML документов комплекта и их сборка в PDF.

Каждая функция берёт данные только своего документа из `KitSpec`. Итоги
считаются по строкам этого же документа, поэтому правка строки в одном
документе меняет его итог и расходится с остальными документами.
"""

import re
from collections.abc import Sequence
from decimal import Decimal
from html import escape

import pymupdf

from eval.gen.fmt import format_amount, format_date, format_qty
from eval.gen.render import html_to_pdf, join, photo_png
from eval.gen.spec import FinReport, Invoice, KitSpec, Line, Party, Payment, total

NUMBER = re.compile(r"[\d ,]+")
"""Ячейка из одного числа: сумма, количество, номер строки или страницы."""


def contract_pdf(kit: KitSpec) -> pymupdf.Document:
    """Собирает договор, техническое задание (приложение 1) и калькуляцию (приложение 2).

    Args:
        kit: Описание комплекта.

    Returns:
        Документ из трёх частей, каждая с новой страницы.
    """
    contract = kit.contract
    ref = f"{escape(contract.number)} от {format_date(contract.signed)}"
    body = f"""
    <h1>ДОГОВОР № {escape(contract.number)}</h1>
    <p class="center">на оказание услуг</p>
    <p class="right">{format_date(contract.signed)}</p>
    <p>{escape(kit.customer.name)}, именуемое в дальнейшем «Заказчик», и
    {escape(kit.contractor.name)}, именуемое в дальнейшем «Исполнитель», заключили
    настоящий договор о нижеследующем.</p>
    <h2>1. Предмет договора</h2>
    <p>1.1. Исполнитель обязуется оказать {escape(contract.subject)} по Техническому
    заданию (Приложение № 1) и Калькуляции (Приложение № 2), а Заказчик обязуется
    принять и оплатить услуги.</p>
    <h2>2. Цена договора</h2>
    <p>2.1. Цена договора составляет {format_amount(total(contract.items))} руб.,
    НДС не облагается.</p>
    <p>2.2. Заказчик оплачивает услуги по акту сдачи-приёмки и счёту Исполнителя.</p>
    <h2>3. Сроки и отчётность</h2>
    <p>3.1. Услуги оказываются с {format_date(contract.start)} по {format_date(contract.end)}.</p>
    <p>3.2. Исполнитель представляет акт сдачи-приёмки, счёт, содержательный отчёт
    и финансовый отчёт с подтверждающими документами.</p>
    <h2>4. Реквизиты сторон</h2>
    {_party("Заказчик", kit.customer)}
    {_party("Исполнитель", kit.contractor)}
    {_signatures()}
    """
    tz = "".join(f"<p>{escape(item.number)}. {escape(item.text)}</p>" for item in contract.tz)
    appendix_1 = f"""
    <p class="right">Приложение № 1 к договору № {ref}</p>
    <h1>ТЕХНИЧЕСКОЕ ЗАДАНИЕ</h1>
    {tz}
    """
    appendix_2 = f"""
    <p class="right">Приложение № 2 к договору № {ref}</p>
    <h1>КАЛЬКУЛЯЦИЯ</h1>
    {_lines_table(contract.items)}
    """
    return join([html_to_pdf(body), html_to_pdf(appendix_1), html_to_pdf(appendix_2)])


def act_pdf(kit: KitSpec) -> pymupdf.Document:
    """Собирает акт сдачи-приёмки с планом из договора и фактом по каждой строке.

    Args:
        kit: Описание комплекта.

    Returns:
        Документ акта.
    """
    act = kit.act
    header = [
        "№",
        "Наименование услуги",
        "Ед. изм.",
        "Кол-во по договору",
        "Стоимость по договору, руб.",
        "Кол-во фактически",
        "Цена за единицу, руб.",
        "Стоимость фактически, руб.",
    ]
    rows = [
        [
            fact.number,
            fact.name,
            fact.unit,
            format_qty(plan.qty),
            format_amount(plan.amount),
            format_qty(fact.qty),
            format_amount(fact.price),
            format_amount(fact.amount),
        ]
        for plan, fact in zip(act.plan, act.fact, strict=True)
    ]
    fact_total = format_amount(total(act.fact))
    rows.append(["", "Итого", "", "", format_amount(total(act.plan)), "", "", fact_total])
    html = f"""
    <h1>АКТ № {escape(act.number)}</h1>
    <p class="center">сдачи-приёмки оказанных услуг по договору
    № {escape(kit.contract.number)} от {format_date(kit.contract.signed)}</p>
    <p class="right">{format_date(act.signed)}</p>
    <p>Заказчик: {escape(kit.customer.name)}, ИНН {escape(kit.customer.inn)}.</p>
    <p>Исполнитель: {escape(kit.contractor.name)}, ИНН {escape(kit.contractor.inn)}.</p>
    <p>Период оказания услуг: с {format_date(act.start)} по {format_date(act.end)}.</p>
    <p>Исполнитель оказал, а Заказчик принял следующие услуги:</p>
    {_table(header, rows, css_class="wide")}
    <p>Всего оказано услуг на сумму {fact_total} руб., НДС не облагается.</p>
    <p>Услуги оказаны в полном объёме и в срок. Претензий по объёму, качеству
    и срокам оказания услуг Заказчик не имеет.</p>
    {_signatures()}
    """
    return html_to_pdf(html)


def invoice_pdf(kit: KitSpec, invoice: Invoice) -> pymupdf.Document:
    """Собирает счёт исполнителя на оплату.

    Args:
        kit: Описание комплекта.
        invoice: Счёт; передаётся отдельно, потому что в комплекте его может не быть.

    Returns:
        Документ счёта.
    """
    header = ["№", "Наименование", "Кол-во", "Ед.", "Цена, руб.", "Сумма, руб."]
    rows = [
        [
            line.number,
            line.name,
            format_qty(line.qty),
            line.unit,
            format_amount(line.price),
            format_amount(line.amount),
        ]
        for line in invoice.lines
    ]
    invoice_total = format_amount(total(invoice.lines))
    rows.append(["", "Итого", "", "", "", invoice_total])
    html = f"""
    <h1>СЧЁТ НА ОПЛАТУ № {escape(invoice.number)} от {format_date(invoice.issued)}</h1>
    {_party("Поставщик", kit.contractor)}
    {_party("Покупатель", kit.customer)}
    <p>Основание: договор № {escape(kit.contract.number)} от {format_date(kit.contract.signed)}.</p>
    {_table(header, rows)}
    <p>Без НДС.</p>
    <p>Всего к оплате: {invoice_total} руб.</p>
    <p>Руководитель ______________ Главный бухгалтер ______________</p>
    """
    return html_to_pdf(html)


def content_report_pdf(kit: KitSpec) -> pymupdf.Document:
    """Собирает содержательный отчёт с разделами по пунктам ТЗ и фотографиями.

    Фото нумеруются сквозь весь отчёт. Под каждым фото стоит подпись с датой
    съёмки, на самом фото отметка даты и времени.

    Args:
        kit: Описание комплекта.

    Returns:
        Документ содержательного отчёта.
    """
    report = kit.content_report
    images: dict[str, bytes] = {}
    sections = []
    for section in report.sections:
        parts = [f"<h2>{escape(section.number)}. {escape(section.title)}</h2>"]
        parts.append(f"<p>{escape(section.text)}</p>")
        for photo in section.photos:
            number = len(images) + 1
            name = f"photo{number}.png"
            images[name] = photo_png(photo.seed, photo.shot_at.strftime("%d.%m.%Y %H:%M"))
            parts.append(f'<p class="center"><img src="{name}" style="width:240px"/></p>')
            parts.append(
                f'<p class="caption">Рисунок {number}. {escape(photo.caption)}, '
                f"{format_date(photo.shot_at.date())}</p>"
            )
        sections.append("".join(parts))
    html = f"""
    <h1>СОДЕРЖАТЕЛЬНЫЙ ОТЧЁТ</h1>
    <p class="center">об оказании услуг по договору № {escape(kit.contract.number)}
    от {format_date(kit.contract.signed)}</p>
    <p>Исполнитель: {escape(kit.contractor.name)}. Заказчик: {escape(kit.customer.name)}.</p>
    <p>Отчётный период: с {format_date(report.start)} по {format_date(report.end)}.</p>
    {"".join(sections)}
    <p class="right">{format_date(report.signed)}</p>
    <p>Исполнитель ______________</p>
    """
    return html_to_pdf(html, images)


def fin_report_pdf(kit: KitSpec) -> pymupdf.Document:
    """Собирает финансовый отчёт: таблицу расходов, затем платёжные поручения.

    Каждое платёжное поручение занимает свою страницу сразу после таблицы.
    Номера этих страниц попадают в графу «Страницы» таблицы, поэтому таблица
    собирается, пока число её страниц не перестанет меняться.

    Args:
        kit: Описание комплекта.

    Returns:
        Документ финансового отчёта вместе с первичкой.
    """
    report = kit.fin_report
    table_pages = 1
    while True:
        table = html_to_pdf(_fin_table_html(kit, report, first_payment_page=table_pages + 1))
        if table.page_count == table_pages:
            break
        table_pages = table.page_count
    payments = [html_to_pdf(_payment_html(kit, payment)) for payment in report.payments]
    return join([table, *payments])


def _fin_table_html(kit: KitSpec, report: FinReport, *, first_payment_page: int) -> str:
    """Записывает страницу финансового отчёта с таблицей расходов.

    Args:
        kit: Описание комплекта.
        report: Финансовый отчёт.
        first_payment_page: Страница PDF, с которой начинаются платёжные поручения.

    Returns:
        HTML первой части отчёта.
    """
    pages = {payment.number: first_payment_page + i for i, payment in enumerate(report.payments)}
    header = [
        "№",
        "Наименование",
        "Ед. изм.",
        "Кол-во план",
        "Кол-во факт",
        "Сумма по договору, руб.",
        "Фактические расходы, руб.",
        "Принято к зачёту, руб.",
        "Подтверждающие документы",
        "Страницы",
    ]
    rows = []
    for row in report.rows:
        refs = [f"п/п № {ref.number} от {format_date(ref.dated)}" for ref in row.refs]
        rows.append(
            [
                row.number,
                row.name,
                row.unit,
                format_qty(row.qty_plan),
                format_qty(row.qty_fact),
                format_amount(row.plan_amount),
                format_amount(row.fact_amount),
                format_amount(row.accepted_amount),
                "; ".join(refs),
                ", ".join(str(pages[ref.number]) for ref in row.refs if ref.number in pages),
            ]
        )
    plan_total = sum((row.plan_amount for row in report.rows), Decimal("0"))
    fact_total = sum((row.fact_amount for row in report.rows), Decimal("0"))
    accepted_total = sum((row.accepted_amount for row in report.rows), Decimal("0"))
    rows.append(
        [
            "",
            "Итого",
            "",
            "",
            "",
            format_amount(plan_total),
            format_amount(fact_total),
            format_amount(accepted_total),
            "",
            "",
        ]
    )
    return f"""
    <h1>ФИНАНСОВЫЙ ОТЧЁТ</h1>
    <p class="center">об использовании средств по договору № {escape(kit.contract.number)}
    от {format_date(kit.contract.signed)}</p>
    <p>Исполнитель: {escape(kit.contractor.name)}. Заказчик: {escape(kit.customer.name)}.</p>
    <p>Отчётный период: с {format_date(report.start)} по {format_date(report.end)}.</p>
    <h2>Финансовый отчёт о произведённых расходах</h2>
    {_table(header, rows, css_class="wide")}
    <p class="right">{format_date(report.signed)}</p>
    <p>Руководитель ______________ Главный бухгалтер ______________</p>
    """


def _payment_html(kit: KitSpec, payment: Payment) -> str:
    """Записывает платёжное поручение исполнителя поставщику.

    Args:
        kit: Описание комплекта; плательщиком выступает исполнитель.
        payment: Платёжное поручение.

    Returns:
        HTML одной страницы первички.
    """
    return f"""
    <h1>ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № {escape(payment.number)}</h1>
    <p class="center">{format_date(payment.paid)}</p>
    <p>Сумма: {format_amount(payment.amount)} руб.</p>
    <p>Плательщик: {escape(kit.contractor.name)}, ИНН {escape(kit.contractor.inn)}.</p>
    <p>Получатель: {escape(payment.payee.name)}, ИНН {escape(payment.payee.inn)}.</p>
    <p>Назначение платежа: {escape(payment.purpose)}</p>
    <p>Списано со счёта плательщика {format_date(payment.paid)}.</p>
    """


def _lines_table(lines: Sequence[Line]) -> str:
    """Записывает таблицу строк калькуляции с итогом.

    Args:
        lines: Строки калькуляции.

    Returns:
        HTML таблицы.
    """
    header = ["№", "Наименование услуги", "Ед. изм.", "Кол-во", "Цена, руб.", "Стоимость, руб."]
    rows = [
        [
            line.number,
            line.name,
            line.unit,
            format_qty(line.qty),
            format_amount(line.price),
            format_amount(line.amount),
        ]
        for line in lines
    ]
    rows.append(["", "Итого", "", "", "", format_amount(total(lines))])
    return _table(header, rows)


def _table(header: Sequence[str], rows: Sequence[Sequence[str]], css_class: str = "") -> str:
    """Записывает таблицу с рамками ячеек.

    Args:
        header: Заголовки граф.
        rows: Строки таблицы; в каждой столько ячеек, сколько граф. Числа не переносятся.
        css_class: Класс таблицы, например `wide` для мелкого шрифта.

    Returns:
        HTML таблицы; значения экранированы.
    """
    head = "".join(f"<th>{escape(cell)}</th>" for cell in header)
    body = "".join("<tr>" + "".join(_cell(cell) for cell in row) + "</tr>" for row in rows)
    attr = f' class="{css_class}"' if css_class else ""
    return f"<table{attr}><tr>{head}</tr>{body}</table>"


def _cell(value: str) -> str:
    """Записывает ячейку таблицы.

    Число не переносится по пробелу между разрядами:
    иначе в узкой графе «2 500,00» распадается в текстовом слое на две строки.

    Args:
        value: Текст ячейки.

    Returns:
        HTML ячейки; значение экранировано.
    """
    if NUMBER.fullmatch(value):
        return f'<td class="num">{escape(value)}</td>'
    return f"<td>{escape(value)}</td>"


def _party(role: str, party: Party) -> str:
    """Записывает реквизиты стороны одним абзацем.

    Args:
        role: Роль стороны в документе, например «Поставщик».
        party: Сторона.

    Returns:
        HTML абзаца.
    """
    return (
        f"<p>{escape(role)}: {escape(party.name)}, ИНН {escape(party.inn)}, "
        f"{escape(party.address)}.</p>"
    )


def _signatures() -> str:
    """Записывает строку подписей сторон.

    Returns:
        HTML абзаца с местами для подписей.
    """
    return "<p>Заказчик ______________ Исполнитель ______________</p>"
