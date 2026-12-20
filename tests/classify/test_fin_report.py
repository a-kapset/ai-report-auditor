"""Разрезка финансового отчёта: титул, таблица и документы первички."""

from auditor import classify
from tests.classify.helpers import blank, doc_of, layout

TITLE = ["УТВЕРЖДАЮ", "Исполнитель", "ФИНАНСОВЫЙ ОТЧЕТ", "по договору"]
TABLE = [
    "Финансовый отчет о произведенных Исполнителем затратах",
    "Калькуляция (смета, спецификация) Фактические затраты",
    "1 2 3 4 5 6 7 8 9",
]
PAYMENT = ["01.05.2026 01.05.2026 0401060", "Поступ. в банк плат.", "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 11"]


def fin(*pages):
    return doc_of([TITLE, TABLE, *pages])


def test_title_table_and_primary_documents():
    doc = fin(
        ["Унифицированная форма № Т-13", "ТАБЕЛЬ учета рабочего времени"],
        ["Отметки о явках и неявках"],
        ["Дата: 01.06.2026", "Бухгалтерская справка", "по заявке"],
        ["Расчет стоимости"],
        PAYMENT,
        ["Банк получателя", "Счет-оферта № AB-1 от 1 апреля 2026 г."],
        ["Внимание! Оплата счета", "Банк получателя", "Счет на оплату № 5 от 30.04.2026"],
        ["Приложение № 1 к постановлению Правительства", "Счет-фактура № 9 от 30.04.2026 (1)"],
        ["1 Услуга по договору", "Счет-оферта №", "AB-1 от 01.04.2026"],
        ["Акт сдачи-приемки № 4 от 30.04.2026", "Основания передачи Договор №Счет-оферта"],
        ["Исх. № 1 в адрес Заказчика", "Дата: 02.06.2026", "Пояснительное письмо"],
    )
    assert layout(classify.split([doc])) == [
        ("fin_title", None, 1, 1),
        ("fin_table", None, 2, 2),
        ("primary", "timesheet", 3, 4),
        ("primary", "labor_statement", 5, 6),
        ("primary", "payment_order", 7, 7),
        ("primary", "offer", 8, 8),
        ("primary", "invoice", 9, 9),
        ("primary", "vat_invoice", 10, 11),
        ("primary", "act", 12, 12),
        ("primary", "letter", 13, 13),
    ]


def test_contents_page_belongs_to_title():
    contents = ["СОДЕРЖАНИЕ", "1. Финансовый отчет о произведенных Исполнителем затратах 3"]
    doc = doc_of([TITLE, contents, TABLE, PAYMENT])
    assert layout(classify.split([doc])) == [
        ("fin_title", None, 1, 2),
        ("fin_table", None, 3, 3),
        ("primary", "payment_order", 4, 4),
    ]


def test_table_spanning_two_pages():
    doc = doc_of([TITLE, TABLE, [*TABLE[:1], "продолжение таблицы"], PAYMENT])
    assert layout(classify.split([doc]))[:2] == [
        ("fin_title", None, 1, 1),
        ("fin_table", None, 2, 3),
    ]


def test_currency_transfer_order_is_payment_order():
    doc = fin(["4. Поручение на перевод иностранной валюты № 1 от 01.05.2026"])
    assert layout(classify.split([doc]))[-1] == ("primary", "payment_order", 3, 3)


def test_separator_header_and_scan_pages_form_one_document():
    # Скан с напечатанным заголовком, затем страницы скана без строк.
    doc = blank(
        fin(
            ["1. Договор № X-1 от 01.04.2026"],
            ["скан"],
            ["скан"],
            ["2. Счет № 77 от 02.04.2026 (с переводом)"],
            ["скан перевода"],
            ["3. Лицензия на осуществление деятельности"],
            ["скан"],
        ),
        4,
        5,
        7,
        9,
    )
    assert layout(classify.split([doc]))[2:] == [
        ("primary", "other", 3, 5),
        ("primary", "invoice", 6, 7),
        ("primary", "other", 8, 9),
    ]


def test_first_primary_page_without_header_is_other():
    doc = blank(fin(["скан"], ["скан"], PAYMENT), 3, 4)
    assert layout(classify.split([doc]))[2:] == [
        ("primary", "other", 3, 4),
        ("primary", "payment_order", 5, 5),
    ]


def test_fx_rate_page():
    doc = fin(["Банк России", "Официальные курсы валют на заданную дату"])
    assert layout(classify.split([doc]))[-1] == ("primary", "fx_rate", 3, 3)


def test_header_low_on_page_is_ignored():
    # Заголовок первички ищется только в верхней части страницы.
    filler = [f"строка {i}" for i in range(60)]
    doc = fin(PAYMENT, [*filler, "Счет на оплату № 5 от 30.04.2026"])
    assert layout(classify.split([doc]))[2:] == [("primary", "payment_order", 3, 4)]


def test_ocr_lines_are_classified_like_text_lines():
    doc = fin(PAYMENT, ["Бухгалтерская справка", "по заявке"])
    page = doc.pages[3]
    ocr_lines = [line.model_copy(update={"channel": "ocr"}) for line in page.lines]
    page = page.model_copy(update={"lines": ocr_lines, "has_text_layer": False})
    doc = doc.model_copy(update={"pages": [*doc.pages[:3], page]})
    assert layout(classify.split([doc]))[-1] == ("primary", "labor_statement", 4, 4)


def test_fin_report_without_table_keeps_title_and_primary():
    doc = doc_of([TITLE, PAYMENT])
    assert layout(classify.split([doc])) == [
        ("fin_title", None, 1, 1),
        ("primary", "payment_order", 2, 2),
    ]


def test_unknown_document_after_known_one_is_other():
    # Заголовок вне словаря начинает новый документ, а не продолжает платёжку.
    doc = fin(PAYMENT, ["ТОВАРНАЯ НАКЛАДНАЯ № 5", "от 01.05.2026"], ["Справка № 3 от 01.05.2026"])
    assert layout(classify.split([doc]))[2:] == [
        ("primary", "payment_order", 3, 3),
        ("primary", "other", 4, 4),
        ("primary", "other", 5, 5),
    ]


def test_reconciliation_act_is_other():
    doc = fin(["Акт сверки взаимных расчетов", "за период"])
    assert layout(classify.split([doc]))[-1] == ("primary", "other", 3, 3)


def test_continuation_page_with_reference_line_stays_in_document():
    # Строка «к платежно-расчетному документу № … от …» не заголовок.
    doc = fin(
        ["Счет-фактура № 9 от 30.04.2026 (1)"],
        ["Продолжение таблицы", "к платежно-расчетному документу № 1 от 01.04.2026"],
    )
    assert layout(classify.split([doc]))[2:] == [("primary", "vat_invoice", 3, 4)]


def test_timesheet_code_only_at_line_start_or_form_label():
    doc = fin(PAYMENT, ["Основание: табель по форме Т-13 приложен"])
    assert layout(classify.split([doc]))[2:] == [("primary", "payment_order", 3, 4)]
