"""Сборка комплекта из пронумерованных строк и записанных ответов модели."""

from datetime import date
from decimal import Decimal

import pytest

from auditor import extract, llm
from auditor.models import DateRange, Kit, Segment, kit_id_for
from tests.factories import make_parsed_doc


def segment(doc, kind, page=1, end=None, primary_kind=None):
    return Segment(
        doc_id=doc.doc_id, kind=kind, page_from=page, page_to=end or page, primary_kind=primary_kind
    )


def cell(raw, line=1, quote=None):
    return {"raw": raw, "quote": quote or raw, "line_ids": [line]}


def recorded(monkeypatch, **responses):
    """Каждый этап получает ответы по порядку документов, без сети."""

    def ask(requests):
        answers = []
        for request in requests:
            stage = request.tag.split(":")[0]
            assert responses.get(stage), request.tag
            answers.append(request.schema.model_validate(responses[stage].pop(0)))
        return answers

    monkeypatch.setattr(llm, "ask_all", ask)


@pytest.mark.parametrize("kind", ["act", "upd"])
def test_period_before_short_dates_and_finance_totals(monkeypatch, kind):
    """Период акта или УПД имеет приоритет, даже когда ФО идёт первым."""
    fin = make_parsed_doc(
        ["Отчёт за март 2024"],
        extra_pages=[
            ["Печать 75,00 от 12.02", "Итог 75,00"],
            [
                "Поручение № 005",
                "от 12.02",
                "Оплата за февраль",
                "Счёт № 031 от 11.02",
                "Сумма 75,00",
            ],
        ],
    )
    act = make_parsed_doc(
        ["Период февраль 2026", "Услуги с 02.02 по 25.02", "от 28.02", "Итого 75,00"]
    )
    docs = [fin, act]
    segments = [
        segment(fin, "fin_title"),
        segment(fin, "fin_table", 2),
        segment(fin, "primary", 3, primary_kind="payment_order"),
        segment(act, kind),
    ]
    recorded(
        monkeypatch,
        header=[
            {"period": cell("март 2024")},
            {
                "period": cell("февраль 2026"),
                "fact_period": cell("с 02.02 по 25.02", 2),
                "doc_date": cell("28.02", 3),
            },
        ],
        tables=[
            {
                "rows": [
                    {
                        "line_ids": [2],
                        "fact_amount": cell("75,00", 2),
                        "doc_refs": [{"doc_date": cell("12.02", 2)}],
                    }
                ],
                "fact_total": cell("75,00", 3),
            },
            {"rows": [], "total": cell("75,00", 4)},
        ],
        primary=[
            {
                "number": cell("№ 005", 4),
                "doc_date": cell("12.02", 5),
                "purpose": cell("Оплата за февраль", 6),
                "periods": [cell("февраль", 6)],
                "payment_kind": "supplier",
                "amount": cell("75,00", 8),
                "refs": [
                    {"kind": "invoice", "number": cell("№ 031", 7), "doc_date": cell("11.02", 7)}
                ],
            }
        ],
    )
    kit = extract.run(docs, segments)
    assert Kit.model_validate_json(kit.model_dump_json()) == kit
    assert kit.kit_id == kit_id_for([fin.doc_id, act.doc_id])
    assert kit.documents == docs and kit.segments == segments and kit.links == []
    assert kit.meta.period.value == DateRange(start=date(2026, 2, 1), end=date(2026, 2, 28))
    fh, ah = kit.headers
    assert (fh.kind, fh.page_from, fh.page_to) == ("fin_report", 1, 2)
    assert fh.period.value is not None
    assert fh.period.value.start.year == 2024
    assert fh.fact_total.value == ah.total.value == 75
    assert ah.doc_date.value == date(2026, 2, 28)
    assert ah.fact_period.value is not None
    assert ah.fact_period.value.start == date(2026, 2, 2)
    (payment,) = kit.primary_docs
    assert payment.doc_date.value == kit.fin_rows[0].doc_refs[0].doc_date.value == date(2026, 2, 12)
    assert payment.number.value == "005" and payment.payment_kind == "supplier"
    assert payment.purpose.status == "grounded" and payment.amount.value == 75
    assert payment.periods[0].value == kit.meta.period.value
    assert payment.refs[0].doc_date.value == date(2026, 2, 11)
    assert payment.refs[0].number.value == "031"


@pytest.mark.parametrize("kind", ["act", "upd"])
def test_service_period_supplies_year_without_reporting_period(monkeypatch, kind):
    """Срок услуг в акте или УПД задаёт год для даты без года."""
    doc = make_parsed_doc(["Услуги с 01.10.2026 по 31.10.2026", "от 12.10"])
    recorded(
        monkeypatch,
        header=[{"fact_period": cell("с 01.10.2026 по 31.10.2026"), "doc_date": cell("12.10", 2)}],
        tables=[{"rows": []}],
    )
    kit = extract.run([doc], [segment(doc, kind)])
    (header,) = kit.headers
    assert header.period.status == "absent"
    assert kit.meta.period.status == "grounded"
    assert kit.meta.period.value == DateRange(start=date(2026, 10, 1), end=date(2026, 10, 31))
    assert kit.meta.period.evidence == header.fact_period.evidence
    assert header.doc_date.value == date(2026, 10, 12)


def test_confirmed_service_period_precedes_financial_report(monkeypatch):
    """При неподтверждённом периоде акта проверяется срок услуг до перехода к ФО."""
    act = make_parsed_doc(["Услуги за март 2026"])
    fin = make_parsed_doc(["Отчёт за май 2025"])
    recorded(
        monkeypatch,
        header=[
            {"period": cell("май 2025")},
            {"period": cell("июль 2024"), "fact_period": cell("март 2026")},
        ],
        tables=[{"rows": []}],
    )
    kit = extract.run([fin, act], [segment(fin, "fin_title"), segment(act, "act")])
    assert kit.headers[1].period.status == "ungrounded"
    assert kit.meta.period.value == DateRange(start=date(2026, 3, 1), end=date(2026, 3, 31))


def test_unconfirmed_service_period_does_not_override_report(monkeypatch):
    """Срок услуг без подтверждения не подменяет период ФО."""
    act = make_parsed_doc(["Акт"])
    fin = make_parsed_doc(["Отчёт за март 2026"])
    recorded(
        monkeypatch,
        header=[{"fact_period": cell("май 2025")}, {"period": cell("март 2026")}],
        tables=[{"rows": []}],
    )
    kit = extract.run([act, fin], [segment(act, "act"), segment(fin, "fin_title")])
    assert kit.headers[0].fact_period.status == "ungrounded"
    assert kit.meta.period.value == DateRange(start=date(2026, 3, 1), end=date(2026, 3, 31))


def test_finance_header_excludes_primary_between_title_and_table(monkeypatch):
    """Строки первички не попадают в запрос шапки ФО и не подтверждают её поля."""
    doc = make_parsed_doc(["Отчёт за март 2026"], extra_pages=[["Поручение № 045"], ["Итог 70,00"]])
    segments = [
        segment(doc, "fin_title"),
        segment(doc, "primary", 2, primary_kind="payment_order"),
        segment(doc, "fin_table", 3),
    ]
    prompts = []

    def answer(requests):
        """Передаёт в ответе номер с чужой страницы для проверки границ шапки."""
        (request,) = requests
        prompts.append(request.user)
        return [
            request.schema.model_validate(
                {
                    "period": cell("март 2026"),
                    "number": cell("№ 045", 2),
                    "fact_total": cell("70,00", 3),
                }
            )
        ]

    monkeypatch.setattr(llm, "ask_all", answer)
    headers, period = extract.headers.extract({doc.doc_id: doc}, segments)
    (header,) = headers
    assert "Поручение" not in prompts[0]
    assert "Отчёт за март 2026" in prompts[0] and "Итог 70,00" in prompts[0]
    assert header.number.status == "ungrounded"
    assert header.number.evidence is None
    assert (header.page_from, header.page_to) == (1, 3)
    assert header.fact_total.value == 70
    assert period.value == DateRange(start=date(2026, 3, 1), end=date(2026, 3, 31))


@pytest.mark.parametrize("has_fin", [True, False])
def test_unverified_period_falls_back_to_reports(monkeypatch, has_fin):
    """Выдуманный период акта не задаёт год для всего комплекта."""
    act = make_parsed_doc(["Акт"])
    report = make_parsed_doc(["июль 2025"])
    docs = [act, report]
    segments = [segment(act, "act"), segment(report, "content_report")]
    headers = [{"period": cell("июль 2023")}, {"period": cell("июль 2025")}]
    if has_fin:
        fin = make_parsed_doc(["июль 2024"])
        docs.append(fin)
        segments.append(segment(fin, "fin_title"))
        headers.append({"period": cell("июль 2024")})
    recorded(monkeypatch, header=headers, tables=[{"rows": []}], report=[{"sections": []}])
    kit = extract.run(docs, segments)
    assert kit.headers[0].period.status == "ungrounded"
    assert kit.meta.period.status == "grounded"
    assert kit.meta.period.value is not None
    assert kit.meta.period.value.start.year == (2024 if has_fin else 2025)


def test_invoice_without_period_preserves_unconfirmed_fields(monkeypatch):
    """Номер сверяется строго, дата без года не получает вымышленный год."""
    doc = make_parsed_doc(["Счёт ABCDEFGHIJ", "от 10.02", "Итого 90,05", "НДС не облагается"])
    recorded(
        monkeypatch,
        header=[
            {
                "number": cell("ABCDEFGHIX"),
                "doc_date": cell("10.02", 2),
                "total": cell("90,05", 3),
                "vat": cell("НДС не облагается", 4),
                "contract_date": cell("11.11.2025", 99),
            }
        ],
    )
    kit = extract.run([doc], [segment(doc, "invoice")])
    (h,) = kit.headers
    assert kit.meta.period.status == "absent"
    assert h.number.status == h.doc_date.status == h.contract_date.status == "ungrounded"
    assert h.doc_date.value is None and h.doc_date.raw == "10.02"
    assert h.total.value == Decimal("90.05") and h.vat.value == 0
    assert h.contract_number.status == "absent"


def test_labor_rows_and_neighboring_primary_documents(monkeypatch):
    """Справка связана с первичкой, суммы не заимствуются у соседней строки или документа."""
    doc = make_parsed_doc(
        [
            "Ставка 25,00 Часы 2 Сумма 50,00",
            "Ставка 30,00 Часы 3",
            "Итог 140,00",
            "НДС 28,00",
            "Всего 168,00",
        ],
        extra_pages=[["Счёт № 18", "RMB 32,10"], ["Поручение № 19"]],
    )
    pieces = [
        segment(doc, "primary", i, primary_kind=kind)
        for i, kind in enumerate(["labor_statement", "invoice", "payment_order"], 1)
    ]
    recorded(
        monkeypatch,
        primary=[
            {
                "rows": [
                    {
                        "line_ids": [1],
                        "rate": cell("25,00"),
                        "hours": cell("2"),
                        "amount": cell("50,00"),
                    },
                    {"line_ids": [2], "amount": cell("50,00")},
                ],
                "total_net": cell("140,00", 3),
                "vat": cell("28,00", 4),
                "total_gross": cell("168,00", 5),
            },
            {"number": cell("№ 18", 6), "amount": cell("RMB 32,10", 7)},
            {"number": cell("№ 18", 6), "payment_kind": "salary", "purpose": cell("Зарплата", 8)},
        ],
    )
    kit = extract.run([doc], pieces)
    labor, invoice, payment = kit.primary_docs
    assert len({p.id for p in kit.primary_docs}) == 3
    (statement,) = kit.labor_statements
    assert statement.primary_doc_id == labor.id
    assert (statement.total_net.value, statement.vat.value, statement.total_gross.value) == (
        140,
        28,
        168,
    )
    row = statement.rows[0]
    assert (row.rate.value, row.hours.value, row.amount.value) == (25, 2, 50)
    assert statement.rows[1].amount.status == "ungrounded"
    assert invoice.currency == "CNY" and invoice.amount.value == Decimal("32.10")
    assert payment.number.status == "ungrounded" and payment.payment_kind is None


def test_scan_figures_and_event_window_share_period(monkeypatch):
    """У одного скана две фигуры, обе привязаны к своему разделу и документу."""
    scan = make_parsed_doc(
        ["ноябрь 2026", "Раздел", "14.11", "15.11"], extra_pages=[["Другой раздел"]], images=[[]]
    )
    for line in scan.pages[0].lines:
        line.channel = "ocr"
    image = scan.pages[0].images[0]
    image.bbox = image.bbox.model_copy(update={"x0": 0, "y0": 0, "x1": 595, "y1": 842})
    other = make_parsed_doc(["Другой документ"])
    contract = make_parsed_doc(["Монтаж 12.11"], extra_pages=[["УПД"], ["Форма акта"]])
    segments = [
        segment(contract, "tz"),
        segment(contract, "regulation", 2),
        segment(contract, "act_form", 3),
        segment(scan, "content_report", 1, 2),
        segment(other, "content_report"),
    ]
    recorded(
        monkeypatch,
        header=[{"period": cell("ноябрь 2026")}, {}],
        report=[
            {
                "sections": [
                    {"line_ids": [2, 3, 4], "periods": [cell("14.11", 3)]},
                    {"line_ids": [5]},
                ]
            },
            {"sections": [{"line_ids": [1]}]},
        ],
        figure=[
            {
                "stamps": [
                    {"kind": "date", "raw": "14.11", "picture": 1},
                    {"kind": "date", "raw": "15.11", "picture": 2},
                ]
            }
        ],
        event_window=[{"stages": [{"name": "Монтаж", "period": cell("12.11")}]}],
    )
    kit = extract.run([contract, scan, other], segments)
    assert kit.meta.regulation_edition == "new"
    assert kit.meta.event_window is not None
    assert kit.meta.event_window.value is not None
    assert kit.meta.event_window.value.start == date(2026, 11, 12)
    assert len(kit.headers) == 2 and not kit.act_rows
    first, second, unrelated = kit.sections
    assert first.period_mentions[0].value is not None
    assert first.period_mentions[0].value.start == date(2026, 11, 14)
    a, b = kit.figures
    assert a.image_id == b.image_id and a.id != b.id
    assert [f.stamps[0].value for f in kit.figures] == [date(2026, 11, 14), date(2026, 11, 15)]
    assert first.figure_ids == [a.id, b.id]
    assert second.figure_ids == unrelated.figure_ids == []


def test_no_stages_or_extracted_documents(monkeypatch):
    """Без дат этапов и отчётных документов пустое окно допустимо."""
    doc = make_parsed_doc(["Техническое задание"])
    recorded(monkeypatch, event_window=[{"stages": []}])
    kit = extract.run([doc], [segment(doc, "tz")])
    assert kit.meta.event_window is None and kit.meta.period.status == "absent"
    assert not kit.headers and not kit.links


def test_calc_and_act_rows_keep_header_and_contract(monkeypatch):
    """Итоги из таблицы дополняют реквизиты акта, строки остаются в своих документах."""
    contract = make_parsed_doc(["Договор"], extra_pages=[["Печать 45,00"]])
    act = make_parsed_doc(
        ["Акт № 001", "Договор № А-03 от 01.02.2026", "Печать 45,00", "Всего 45,00"]
    )
    recorded(
        monkeypatch,
        header=[
            {
                "number": cell("№ 001"),
                "contract_number": cell("№ А-03", 2),
                "contract_date": cell("01.02.2026", 2),
            }
        ],
        tables=[
            {"rows": [{"line_ids": [2], "amount": cell("45,00", 2)}]},
            {
                "rows": [{"line_ids": [3], "fact_amount": cell("45,00", 3)}],
                "total": cell("45,00", 4),
            },
        ],
    )
    kit = extract.run(
        [contract, act],
        [
            segment(contract, "contract_body"),
            segment(contract, "calculation", 2),
            segment(act, "act"),
        ],
    )
    (header,) = kit.headers
    assert header.number.value == "001" and header.contract_number.value == "A-03"
    assert header.contract_date.value == date(2026, 2, 1)
    assert (
        header.total.value
        == kit.act_rows[0].fact_amount.value
        == kit.work_items[0].amount.value
        == 45
    )
    assert kit.work_items[0].doc_id == contract.doc_id
    assert kit.act_rows[0].doc_id == act.doc_id


def test_percentage_is_not_money(monkeypatch):
    """Ошибочный ответ со ставкой вместо суммы сохраняет исходную запись."""
    doc = make_parsed_doc(["НДС 12%"])
    recorded(monkeypatch, header=[{"vat_rate": cell("12%"), "total": cell("12%")}])
    (header,) = extract.run([doc], [segment(doc, "invoice")]).headers
    assert header.vat_rate.value == 12
    assert header.total.status == "ungrounded" and header.total.raw == "12%"


def test_unreadable_pages_do_not_shift_batched_replies(monkeypatch):
    """Пустые страницы оставляют пропуски на своих местах в пакете ответов."""
    doc = make_parsed_doc([], extra_pages=[[], ["Счёт № 017"]])
    recorded(monkeypatch, primary=[{"number": cell("№ 017")}])
    kit = extract.run(
        [doc],
        [
            segment(doc, "fin_table"),
            segment(doc, "primary", 2),
            segment(doc, "primary", 3, primary_kind="invoice"),
        ],
    )
    assert kit.headers[0].total.status == "absent" and kit.fin_rows == []
    first, second = kit.primary_docs
    assert first.kind == "other" and first.number.status == "absent"
    assert second.number.value == "017" and second.page_from == 3


def test_no_cross_document_guess_for_foreign_segment(monkeypatch):
    """Чужая страница не должна попасть в запрос к модели."""
    doc = make_parsed_doc(["Счёт № 5"])
    recorded(monkeypatch)
    with pytest.raises(ValueError, match="Сегмент"):
        extract.run([doc], [segment(doc, "invoice", 2)])


def test_period_with_year_word_sets_context(monkeypatch):
    """Месяц с суффиксом «года» оставляет дословную цитату и задаёт год для счёта."""
    report = make_parsed_doc(["Отчёт за октябрь 2026 года"])
    invoice = make_parsed_doc(["Счёт от 01.10"])
    recorded(
        monkeypatch, header=[{"period": cell("октябрь 2026 года")}, {"doc_date": cell("01.10")}]
    )
    kit = extract.run(
        [report, invoice], [segment(report, "fin_title"), segment(invoice, "invoice")]
    )
    assert kit.headers[1].doc_date.value == date(2026, 10, 1)
    assert kit.meta.period.evidence is not None
    assert kit.meta.period.evidence.quote == "октябрь 2026 года"


def test_period_split_across_lines_confirmed_from_first_line(monkeypatch):
    """Период, продолженный на следующей строке, подтверждается, когда модель назвала первую."""
    act = make_parsed_doc(
        ["Оказаны услуги за период с 01.11.2025 по", "30.11.2025, услуги приняты", "Итого 75,00"]
    )
    recorded(
        monkeypatch,
        tables=[{"rows": []}],
        header=[
            {
                "period": cell(
                    "с 01.11.2025 по 30.11.2025", 1, "за период с 01.11.2025 по 30.11.2025"
                )
            }
        ],
    )

    kit = extract.run([act], [segment(act, "act")])

    (h,) = kit.headers
    assert h.period.status == "grounded"
    assert h.period.value == DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30))
    assert h.period.evidence is not None and h.period.evidence.line_ids == [1, 2]
    assert kit.meta.period.status == "grounded"


def test_quoted_act_dates_confirmed(monkeypatch):
    """Даты акта в кавычках («30» ноября 2025 г.) подтверждаются и задают фактический срок."""
    act = make_parsed_doc(
        [
            "«30» ноября 2025 г., Москва",
            "по Договору от «11» июля 2025 г. № 1",
            "Фактический срок оказания услуг с «01» ноября 2025г. по «30» ноября 2025г.",
        ]
    )
    recorded(
        monkeypatch,
        tables=[{"rows": []}],
        header=[
            {
                "doc_date": cell("30 ноября 2025", 1, "«30» ноября 2025 г., Москва"),
                "contract_date": cell("«11» июля 2025", 2, "от «11» июля 2025 г."),
                "fact_period": cell(
                    "с «01» ноября 2025г. по «30» ноября 2025г.",
                    3,
                    "с «01» ноября 2025г. по «30» ноября 2025г.",
                ),
            }
        ],
    )

    (h,) = extract.run([act], [segment(act, "act")]).headers

    assert (h.doc_date.status, h.doc_date.value) == ("grounded", date(2025, 11, 30))
    assert (h.contract_date.status, h.contract_date.value) == ("grounded", date(2025, 7, 11))
    assert h.fact_period.status == "grounded"
    assert h.fact_period.value == DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30))


def test_quote_from_other_document_page_not_confirmed(monkeypatch):
    """Шире область только в пределах своих страниц: строка другого сегмента не подтверждает."""
    doc = make_parsed_doc(["Акт без периода", "Итого 75,00"], extra_pages=[["Период март 2025"]])
    recorded(
        monkeypatch,
        tables=[{"rows": []}],
        header=[{"period": cell("март 2025", 3, "Период март 2025")}],
    )

    (h,) = extract.run([doc], [segment(doc, "act")]).headers

    assert h.period.status == "ungrounded"


def report_header(monkeypatch, kind, line, answer):
    """Шапка одного документа вида kind по одной строке и записанному ответу."""
    doc = make_parsed_doc([line, "Итого 75,00"])
    replies = {"header": [answer]}
    if kind == "act":
        replies["tables"] = [{"rows": []}]
    if kind == "content_report":
        replies["report"] = [{"sections": []}]
    recorded(monkeypatch, **replies)
    (h,) = extract.run([doc], [segment(doc, kind)]).headers
    return h


def test_contract_number_moved_from_report_number(monkeypatch):
    """Номер договора, который модель положила в номер СО, переходит в contract_number."""
    line = "по Договору от «28» февраля 2025 года № М99-1-1"
    h = report_header(monkeypatch, "content_report", line, {"number": cell("М99-1-1")})

    assert h.number.status == "absent"
    assert (h.contract_number.status, h.contract_number.value) == ("grounded", "M99-1-1")


def test_report_number_equal_to_contract_number_cleared(monkeypatch):
    """Номер отчёта, совпавший с номером договора, становится пустым."""
    line = "по договору от 11 июля 2025 года № К99-101"
    answer = {"number": cell("К99-101"), "contract_number": cell("К99-101")}
    h = report_header(monkeypatch, "content_report", line, answer)

    assert h.number.status == "absent"
    assert h.contract_number.value == "K99-101"


def test_own_report_number_without_contract_kept(monkeypatch):
    """Собственный номер отчёта без слова «договор» в строке не переносится."""
    h = report_header(monkeypatch, "content_report", "Отчёт № 3 за март", {"number": cell("3")})

    assert (h.number.status, h.number.value) == ("grounded", "3")
    assert h.contract_number.status == "absent"


def test_act_number_not_moved_to_contract(monkeypatch):
    """Номер акта не переносится, даже если в строке есть слово «договор»."""
    line = "Акт № 12 по договору № М99-1-1"
    h = report_header(monkeypatch, "act", line, {"number": cell("12")})

    assert (h.number.status, h.number.value) == ("grounded", "12")
    assert h.contract_number.status == "absent"


def test_number_date_amount_from_far_line_not_confirmed(monkeypatch):
    """Число, дата и номер из строки дальше двух от названной моделью не подтверждаются."""
    doc = make_parsed_doc(
        [
            "Счёт № 15",
            "Получатель ООО Ромашка",
            "Банк",
            "Счёт банка",
            "по договору № 42 от 03.02.2025",
        ]
    )
    far = {"raw": "42", "quote": "№ 42", "line_ids": [1]}
    recorded(
        monkeypatch,
        header=[
            {
                "number": far,
                "doc_date": {"raw": "03.02.2025", "quote": "03.02.2025", "line_ids": [1]},
                "total": {"raw": "42", "quote": "№ 42", "line_ids": [1]},
            }
        ],
    )

    (h,) = extract.run([doc], [segment(doc, "invoice")]).headers

    assert h.number.status == h.doc_date.status == h.total.status == "ungrounded"


def test_text_value_found_beyond_neighbor_lines(monkeypatch):
    """Текстовое значение первички ищется по всем строкам документа, а не только рядом."""
    doc = make_parsed_doc(
        ["Платёжное поручение № 19", "Сумма 75,00", "Банк", "Счёт банка", "Оплата по счёту № 18"]
    )
    recorded(
        monkeypatch,
        primary=[
            {
                "number": cell("19", 1),
                "purpose": {
                    "raw": "Оплата по счёту № 18",
                    "quote": "Оплата по счёту № 18",
                    "line_ids": [1],
                },
            }
        ],
    )

    (p,) = extract.run([doc], [segment(doc, "primary", primary_kind="payment_order")]).primary_docs

    assert p.purpose.status == "grounded"
    assert p.number.status == "grounded"


def test_report_own_number_before_contract_number_kept(monkeypatch):
    """В строке «Отчёт № 7 по договору № 42» номер 7 остаётся номером отчёта."""
    h = report_header(
        monkeypatch, "content_report", "Отчёт № 7 по договору № 42", {"number": cell("7")}
    )

    assert (h.number.status, h.number.value) == ("grounded", "7")
    assert h.contract_number.status == "absent"


@pytest.mark.parametrize(
    "raw",
    ["№ К99-55 от 05.02.2026", "К99-55 от «5» февраля 2026 г.", "дог. К99-55", "Договору № К99-55"],
)
def test_contract_number_cut_before_date(monkeypatch, raw):
    """Модель записала номер с датой или словом «договор»: в номер идёт только номер."""
    line = f"Договор на организацию участия {raw}"
    h = report_header(monkeypatch, "act", line, {"contract_number": cell(raw)})

    assert (h.contract_number.status, h.contract_number.value) == ("grounded", "K99-55")
