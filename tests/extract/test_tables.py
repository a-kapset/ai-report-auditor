import json
from datetime import date
from decimal import Decimal

import httpx2
import pymupdf
import pytest

from auditor import ingest, llm
from auditor.config import Settings
from auditor.extract.tables import extract
from auditor.models import DateRange, Segment
from tests.factories import make_header, make_parsed_doc
from tests.ingest.pdfs import new_page, put, text_width


@pytest.fixture(params=["lines", "pdf"])
def table_doc(request, tmp_path, monkeypatch):
    """Проверяет один ответ модели на готовых строках и на разборе PDF из 3.1."""
    if request.param == "lines":
        return make_parsed_doc

    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))

    def parse_pdf(lines, *, extra_pages=()):
        path = tmp_path / "table.pdf"
        with pymupdf.open() as pdf:
            for texts in (lines, *extra_pages):
                page = new_page(pdf, width=450, height=260)
                for i, text in enumerate(texts):
                    # Записываем справа налево: порядок чтения задают координаты.
                    x = 430
                    for word in reversed(text.split()):
                        x -= text_width(word)
                        put(page, x, 40 + i * 24, word)
                        x -= 10
            pdf.save(path)
        return ingest.parse(path)

    return parse_pdf


def cell(raw, line, quote=None):
    return {"raw": raw, "line_ids": [line], "quote": quote or raw}


def segment(doc, kind):
    return Segment(
        doc_id=doc.doc_id, kind=kind, primary_kind=None, page_from=1, page_to=len(doc.pages)
    )


def run(monkeypatch, doc, kind, answer, **kwargs):
    def recorded(requests):
        (request,) = requests
        return [request.schema.model_validate_json(json.dumps(answer))]

    monkeypatch.setattr(llm, "ask_all", recorded)
    return extract(doc, segment(doc, kind), **kwargs)


def test_old_form_does_not_borrow_expenses_for_offset(monkeypatch, table_doc):
    """Старая форма не заимствует расходы для зачёта."""
    doc = table_doc(
        [
            "Наименование Количество по плану Фактические расходы",
            "Печать 7 84,00",
            "Итого 84,00",
        ]
    )
    answer = {
        "accepted_heading": cell("Фактические расходы", 1),
        "qty_fact_heading": cell(
            "Количество по плану", 1, "Количество по плану Фактические расходы"
        ),
        "rows": [
            {
                "line_ids": [2],
                "name": cell("Печать", 2),
                "qty_plan": cell("7", 2),
                "qty_fact": cell("7", 2),
                "fact_amount": cell("84,00", 2),
                "accepted_amount": cell("84,00", 2),
            }
        ],
        "fact_total": cell("84,00", 3),
        "total": cell("84,00", 3),
    }
    result = run(monkeypatch, doc, "fin_table", answer)
    (row,) = result.fin_rows
    assert row.qty_plan.value == Decimal(7)
    assert row.fact_amount.status == "grounded"
    assert row.qty_fact.status == row.accepted_amount.status == "absent"
    assert result.header.kind == "fin_report"
    assert result.header.fact_total.value == Decimal(84)
    assert result.header.total.status == "absent"


@pytest.mark.parametrize(
    ("first_label", "second", "ids", "expected"),
    [
        ("план", "Кол-", [1, 2, 3], "grounded"),
        ("план", "Расходы", [1, 2, 3], "absent"),
        ("план", "Кол-", [1, 3], "absent"),
        ("факт", "Кол-", [1, 2, 3], "absent"),
    ],
)
def test_header_wrap_in_one_column(tmp_path, monkeypatch, first_label, second, ids, expected):
    """Перенос заголовка в одной графе обрабатывается."""
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    path = tmp_path / "columns.pdf"
    with pymupdf.open() as pdf:
        page = new_page(pdf)
        for x, label, top in [(60, first_label, "Кол-"), (140, "факт", second)]:
            put(page, x, 40, top)
            put(page, x, 55, "во" if top == "Кол-" else "руб.")
            put(page, x, 70, label)
        put(page, 60, 95, "7")
        put(page, 140, 95, "5")
        pdf.save(path)
    doc = ingest.parse(path)
    answer = {
        "qty_fact_heading": {"raw": "Кол-во факт", "line_ids": ids, "quote": "Кол- во факт"},
        "rows": [{"line_ids": [4], "qty_fact": cell("5", 4)}],
    }
    (row,) = run(monkeypatch, doc, "fin_table", answer).fin_rows
    assert row.qty_fact.status == expected


def test_five_rows_share_confirmed_amount_once(monkeypatch, table_doc):
    """Пять строк делят подтверждённую сумму один раз."""
    doc = table_doc(
        [
            "Наименование Принято к зачёту",
            "Текст",
            "Макет",
            "72,15",
            "Фото",
            "Стиль",
            "Печать",
            "Итог 72,15",
        ]
    )
    rows = [
        {"line_ids": [i], "name": cell(name, i), "amount_group": "g"}
        for i, name in [(2, "Текст"), (3, "Макет"), (5, "Фото"), (6, "Стиль"), (7, "Печать")]
    ]
    rows[0]["accepted_amount"] = cell("72,15", 4)
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {"accepted_heading": cell("Принято к зачёту", 1), "rows": rows, "total": cell("72,15", 8)},
    )
    assert len(result.fin_rows) == 5
    assert len({row.amount_group for row in result.fin_rows}) == 1
    for row in result.fin_rows:
        assert row.amount_group
        assert row.accepted_amount.status == "grounded"
        assert row.accepted_amount.value == Decimal("72.15")
        assert row.accepted_amount.evidence.line_ids == [4]
        assert row.accepted_amount.evidence.bbox is not None
    assert result.differences == []


def test_standalone_row_does_not_get_foreign_amount(monkeypatch):
    """Отдельная строка не получает чужую сумму."""
    doc = make_parsed_doc(["Печать", "Доставка 67,23"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [{"line_ids": [1], "name": cell("Печать", 1), "fact_amount": cell("67,23", 2)}],
        },
    )
    amount = result.fin_rows[0].fact_amount
    assert (amount.status, amount.raw, amount.evidence) == ("ungrounded", "67,23", None)


def test_calc_across_two_pages_with_hours_and_rate(monkeypatch, table_doc):
    """Калькуляция через две страницы с часами и ставкой извлекается."""
    doc = table_doc(
        ["Работа Количество Цена Стоимость Часы Ставка"],
        extra_pages=[["Печать 3 21,00 63,00 6 10,50", "Итого 63,00"]],
    )
    answer = {
        "rows": [
            {
                "line_ids": [2],
                "name": cell("Печать", 2),
                "qty": cell("3", 2),
                "price": cell("21,00", 2),
                "amount": cell("63,00", 2),
                "hours": cell("6", 2),
                "rate": cell("10,50", 2),
            }
        ],
        "total": cell("63,00", 3),
    }

    def recorded(requests):
        (request,) = requests
        assert "L001: Работа" in request.user and "L002: Печать" in request.user
        return [request.schema.model_validate(answer)]

    monkeypatch.setattr(llm, "ask_all", recorded)
    result = extract(doc, segment(doc, "calculation"))
    (item,) = result.work_items
    assert item.page_from == item.page_to == 2
    assert item.hours is not None and item.rate is not None
    assert item.hours.value == 6 and item.rate.value == Decimal("10.50")
    assert item.amount.status == "grounded"
    assert item.amount.evidence is not None
    assert item.amount.evidence.page == 2
    assert item.amount.evidence.line_ids == [2]
    assert item.amount.evidence.bbox is not None
    assert result.differences == []


@pytest.mark.parametrize("kind", ["act", "upd"])
def test_net_amount_and_deduction_join_different_checks(monkeypatch, kind, table_doc):
    """Стоимость без налога и вычет участвуют в разных сверках."""
    doc = table_doc(["Печать 4 25,00 100,00 120,00", "Всего 120,00", "Вычет 8,00", "Итого 112,00"])
    result = run(
        monkeypatch,
        doc,
        kind,
        {
            "rows": [
                {
                    "line_ids": [1],
                    "fact_qty": cell("4", 1),
                    "price": cell("25,00", 1),
                    "fact_amount_net": cell("100,00", 1),
                    "fact_amount": cell("120,00", 1),
                }
            ],
            "subtotal": cell("120,00", 2),
            "deduction": cell("8,00", 3),
            "total": cell("112,00", 4),
        },
    )
    assert result.act_rows[0].fact_amount_net is not None
    assert result.act_rows[0].fact_amount_net.status == "grounded"
    assert result.act_rows[0].fact_amount_net.value == Decimal(100)
    assert result.header.total.value == Decimal(112)
    assert result.header.kind == kind
    assert result.differences == []


def test_arithmetic_distinguishes_row_and_total_discrepancy(monkeypatch):
    """Арифметика различает расхождение строки и итога."""
    doc = make_parsed_doc(["Печать 4 30,00 110,00", "Итого 105,00"])
    result = run(
        monkeypatch,
        doc,
        "act",
        {
            "rows": [
                {
                    "line_ids": [1],
                    "fact_qty": cell("4", 1),
                    "price": cell("30,00", 1),
                    "fact_amount": cell("110,00", 1),
                }
            ],
            "total": cell("105,00", 2),
        },
    )
    assert [(d.expected, d.actual) for d in result.differences] == [(120, 110), (110, 105)]
    assert result.act_rows[0].fact_amount.value == Decimal(110)


def test_fin_row_keeps_reference_and_page_range(monkeypatch):
    """Финансовая строка хранит ссылку и диапазон страниц."""
    doc = make_parsed_doc(["Кол-во факт Документы Страницы", "5 № А-08 от 17.03.26 4–6, 9"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "qty_fact_heading": cell("Кол-во факт", 1),
            "rows": [
                {
                    "line_ids": [2],
                    "qty_fact": cell("5", 2),
                    "pages_raw": cell("4–6, 9", 2),
                    "doc_refs": [
                        {
                            "kind": "invoice",
                            "number": cell("№ А-08", 2),
                            "doc_date": cell("17.03.26", 2),
                        }
                    ],
                }
            ],
        },
    )
    (row,) = result.fin_rows
    assert row.qty_fact.value == 5
    assert row.pages == [4, 5, 6, 9]
    (ref,) = row.doc_refs
    assert ref.number.value == "A-08"
    assert ref.doc_date.value == date(2026, 3, 17)
    assert ref.number.status == ref.doc_date.status == "grounded"


@pytest.mark.parametrize(
    ("raw", "period", "expected"),
    [
        ("15.11", DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30)), date(2025, 11, 15)),
        ("15.01", DateRange(start=date(2025, 12, 1), end=date(2026, 1, 31)), date(2026, 1, 15)),
        (
            "15.11.24",
            DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30)),
            date(2024, 11, 15),
        ),
        ("15.11", None, None),
        ("15.11", DateRange(start=date(2024, 1, 1), end=date(2025, 12, 31)), None),
    ],
)
def test_reference_year_defined_by_date_and_kit_period(monkeypatch, raw, period, expected):
    """Год ссылки определяется по дате и периоду комплекта."""
    quote = f"от {raw}"
    doc = make_parsed_doc([f"Счёт {quote}"])
    ref = {"kind": "invoice", "doc_date": cell(raw, 1, quote)}
    answer = {"rows": [{"line_ids": [1], "doc_refs": [ref]}]}
    kwargs = {} if period is None else {"period": period}
    result = run(monkeypatch, doc, "fin_table", answer, **kwargs)
    field = result.fin_rows[0].doc_refs[0].doc_date
    assert field.raw == raw
    assert field.value == expected
    if expected is None:
        assert field.status == "ungrounded" and field.evidence is None
    else:
        assert field.status == "grounded"
        assert field.evidence is not None and field.evidence.quote == quote


@pytest.mark.parametrize(
    ("raw", "status"), [("ABCDEFGHIJ", "grounded"), ("ABCDEFGHIX", "ungrounded")]
)
def test_letter_document_number_requires_exact_match(monkeypatch, raw, status):
    """Буквенный номер документа требует точного совпадения."""
    doc = make_parsed_doc(["Счёт ABCDEFGHIJ"])
    ref = {"kind": "invoice", "number": cell(raw, 1)}
    answer = {"rows": [{"line_ids": [1], "doc_refs": [ref]}]}
    result = run(monkeypatch, doc, "fin_table", answer)
    assert result.fin_rows[0].doc_refs[0].number.status == status


def test_inconsistent_copies_of_shared_amount_not_confirmed(monkeypatch):
    """Несогласованные копии общей суммы не подтверждаются."""
    doc = make_parsed_doc(["Текст 10,00", "Макет 12,00", "Итого 22,00"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [
                {"line_ids": [1], "amount_group": "g", "fact_amount": cell("10,00", 1)},
                {"line_ids": [2], "amount_group": "g", "fact_amount": cell("12,00", 2)},
            ],
            "fact_total": cell("22,00", 3),
        },
    )
    assert [r.fact_amount.status for r in result.fin_rows] == ["ungrounded", "ungrounded"]
    assert result.differences == []


def test_without_offset_column_old_total_removed_from_header_copy(monkeypatch):
    """При отсутствии графы зачёта старый итог убирается из копии шапки."""
    doc = make_parsed_doc(["Печать 43,21", "Итого 43,21"])
    original = make_header("fin_report", doc_id=doc.doc_id)
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [{"line_ids": [1], "fact_amount": cell("43,21", 1)}],
            "fact_total": cell("43,21", 2),
        },
        header=original,
    )
    assert result.header.number == original.number
    assert result.header.total.status == "absent"
    assert original.total.status == "grounded"


def test_missing_amount_excludes_total_check(monkeypatch):
    """Пропущенная сумма исключает сверку итога."""
    doc = make_parsed_doc(["Текст 18,00", "Макет", "Итого 40,00"])
    result = run(
        monkeypatch,
        doc,
        "calculation",
        {
            "rows": [{"line_ids": [1], "amount": cell("18,00", 1)}, {"line_ids": [2]}],
            "total": cell("40,00", 3),
        },
    )
    assert result.work_items[1].amount.status == "absent"
    assert result.differences == []


def test_amount_in_cell_currency_not_compared_with_rubles(monkeypatch):
    """Стоимость в валюте из ячейки не сравнивается с рублями."""
    doc = make_parsed_doc(["Текст RMB 19,11", "Итого 200,00"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [{"line_ids": [1], "fact_amount": cell("RMB 19,11", 1)}],
            "fact_total": cell("200,00", 2),
        },
    )
    assert result.fin_rows[0].currency == "CNY"
    assert result.fin_rows[0].fact_amount.status == "grounded"
    assert result.differences == []


def test_calc_total_checked_separately_from_rows(monkeypatch):
    """Итог калькуляции проверяется отдельно от строк."""
    doc = make_parsed_doc(["Строка 17,00", "Всего 19,00"])
    result = run(
        monkeypatch,
        doc,
        "calculation",
        {"rows": [{"line_ids": [1], "amount": cell("17,00", 1)}], "total": cell("19,00", 2)},
    )
    (difference,) = result.differences
    assert (difference.expected, difference.actual) == (17, 19)


def test_client_reads_recorded_response_through_table_schema(tmp_path, monkeypatch):
    """Клиент читает записанный ответ через схему таблицы."""
    doc = make_parsed_doc(["Ввод 46,80"])
    answer = {"rows": [{"line_ids": [1], "name": cell("Ввод", 1), "amount": cell("46,80", 1)}]}

    def respond(request):
        body = json.loads(request.content)
        assert '"rows"' in body["messages"][0]["content"]
        return httpx2.Response(
            200,
            json={
                "id": "completion",
                "object": "chat.completion",
                "created": 0,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(answer)},
                    }
                ],
            },
        )

    settings = Settings(
        llm_base_url="http://llm.test/v1", llm_api_key="test", llm_model="test", cache_dir=tmp_path
    )
    client = llm.LLMClient(settings, transport=httpx2.MockTransport(respond), max_retries=0)
    monkeypatch.setattr(llm, "ask_all", client.ask_all)
    result = extract(doc, segment(doc, "calculation"))
    (item,) = result.work_items
    assert item.amount.status == "grounded"
    assert item.amount.value == Decimal("46.80")


@pytest.mark.parametrize(
    ("first", "second", "total", "expected"),
    [
        ("100,00", "200,00", "299,00", [("total", 300, 299)]),
        ("150,00", "150,00", "300,00", []),
    ],
)
def test_shared_fact_and_separate_offset(monkeypatch, first, second, total, expected):
    """Общий факт и раздельный зачёт извлекаются."""
    doc = make_parsed_doc(
        [
            "Фактические расходы Принято к зачёту",
            f"Вёрстка {first}",
            "300,00",
            f"Печать {second}",
            "Итого факт 300,00",
            f"Итого зачёт {total}",
        ]
    )
    answer = {
        "accepted_heading": cell("Принято к зачёту", 1),
        "rows": [
            {
                "line_ids": [2],
                "amount_group": "g",
                "fact_amount": cell("300,00", 3),
                "accepted_amount": cell(first, 2),
            },
            {"line_ids": [4], "amount_group": "g", "accepted_amount": cell(second, 4)},
        ],
        "fact_total": cell("300,00", 5),
        "total": cell(total, 6),
    }
    result = run(monkeypatch, doc, "fin_table", answer)
    a, b = result.fin_rows
    assert a.amount_group and a.amount_group == b.amount_group
    assert a.fact_amount == b.fact_amount
    assert a.fact_amount.value == 300 and a.fact_amount.evidence.line_ids == [3]
    assert [(d.field, d.expected, d.actual) for d in result.differences] == expected
    for row, amount, line in [(a, first, 2), (b, second, 4)]:
        assert row.accepted_amount.status == "grounded"
        assert row.accepted_amount.value == Decimal(amount.replace(",", "."))
        assert row.accepted_amount.evidence.line_ids == [line]


@pytest.mark.parametrize(
    ("printed", "second", "expected"),
    [
        ("150,00", "150,00", [("fact_total", 300, 299)]),
        ("175,00", "175,00", [("fact_total", 325, 299)]),
        ("нет суммы", "999,00", []),
    ],
)
def test_shared_offset_does_not_substitute_fact_in_rows(monkeypatch, printed, second, expected):
    """Общий зачёт не подменяет факт в строках."""
    doc = make_parsed_doc(
        [
            "Фактические расходы Принято к зачёту",
            "Вёрстка 150,00",
            "250,00",
            f"Печать {printed}",
            "Итого факт 299,00",
            "Итого зачёт 250,00",
        ]
    )
    answer = {
        "accepted_heading": cell("Принято к зачёту", 1),
        "rows": [
            {
                "line_ids": [i],
                "amount_group": "g",
                "fact_amount": cell(amount, i),
                "accepted_amount": cell("250,00", 3),
            }
            for i, amount in [(2, "150,00"), (4, second)]
        ],
        "fact_total": cell("299,00", 5),
        "total": cell("250,00", 6),
    }
    result = run(monkeypatch, doc, "fin_table", answer)
    a, b = result.fin_rows
    assert a.accepted_amount == b.accepted_amount
    assert a.accepted_amount.evidence.line_ids == [3]
    assert a.fact_amount.value == 150 and a.fact_amount.evidence.line_ids == [2]
    if printed == second:
        assert b.fact_amount.status == "grounded"
        assert b.fact_amount.evidence.line_ids == [4]
    else:
        assert b.fact_amount.status == "ungrounded"
    assert [(d.field, d.expected, d.actual) for d in result.differences] == expected


def _placed_doc(rows):
    """Документ, где слова стоят в заданных колонках: rows = [[(слово, x0), ...], ...]."""
    from auditor.models import BBox, Word

    doc = make_parsed_doc([" ".join(word for word, _ in row) for row in rows])
    page = doc.pages[0]
    lines = []
    for source, row in zip(page.lines, rows, strict=True):
        y0, y1 = source.bbox.y0, source.bbox.y1
        words = [
            Word(text=word, bbox=BBox(x0=x0, x1=x0 + 6 * len(word), y0=y0, y1=y1))
            for word, x0 in row
        ]
        bbox = BBox(x0=words[0].bbox.x0, x1=words[-1].bbox.x1, y0=y0, y1=y1)
        lines.append(source.model_copy(update={"words": words, "bbox": bbox}))
    return doc.model_copy(update={"pages": [page.model_copy(update={"lines": lines})]})


@pytest.mark.parametrize("kind", ["act", "upd"])
def test_row_name_wrapped_in_cell_grounded(monkeypatch, kind):
    """Наименование, перенесённое на строку ниже внутри ячейки, подтверждается цитатой."""
    doc = _placed_doc(
        [
            [("2", 0), ("Монтаж", 20), ("3", 100), ("секции", 110), ("42", 300)],
            [("(павильон)", 20)],
            [("Итого", 0), ("42", 300)],
        ]
    )
    result = run(
        monkeypatch,
        doc,
        kind,
        {
            "rows": [
                {
                    "line_ids": [1],
                    "number": cell("2", 1),
                    "name": {
                        "raw": "Монтаж 3 секции (павильон)",
                        "quote": "Монтаж 3 секции (павильон)",
                        "line_ids": [1, 2],
                    },
                    "fact_amount": cell("42", 1),
                }
            ],
            "total": cell("42", 3),
        },
    )
    (row,) = result.act_rows
    assert row.name.status == "grounded"
    assert row.name.value == "Монтаж 3 секции (павильон)"


@pytest.mark.parametrize("label", ["ИТОГО, в т.ч. НДС 5%", "НДС 5%", "Всего", "в т.ч. НДС"])
def test_total_and_vat_rows_are_not_positions(monkeypatch, label):
    """Строки итога и налога без номера позиции в строки таблицы не попадают."""
    doc = make_parsed_doc(["1 Печать 84,00", f"{label} 84,00"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [
                {
                    "line_ids": [1],
                    "number": cell("1", 1),
                    "name": cell("Печать", 1),
                    "plan_amount": cell("84,00", 1),
                },
                {"line_ids": [2], "name": cell(label, 2), "plan_amount": cell("84,00", 2)},
            ],
        },
    )
    assert [row.name.value for row in result.fin_rows] == ["Печать"]


def test_numbered_position_named_like_vat_is_kept(monkeypatch):
    """Позиция с номером остаётся, даже если её название начинается со слова «НДС»."""
    doc = make_parsed_doc(["3 НДС-консультация 84,00"])
    result = run(
        monkeypatch,
        doc,
        "fin_table",
        {
            "rows": [
                {
                    "line_ids": [1],
                    "number": cell("3", 1),
                    "name": cell("НДС-консультация", 1),
                    "plan_amount": cell("84,00", 1),
                },
            ],
        },
    )
    assert len(result.fin_rows) == 1


def test_row_name_starting_line_above_grounded(monkeypatch):
    """Наименование, начатое строкой выше номера позиции, подтверждается цитатой."""
    doc = _placed_doc(
        [
            [("Подготовка", 75), ("макета", 140), ("для", 190), ("печатных-", 214)],
            [("6.", 53), ("буклетов", 75), ("услуга", 291), ("250", 395)],
        ]
    )
    result = run(
        monkeypatch,
        doc,
        "calculation",
        {
            "rows": [
                {
                    "line_ids": [2],
                    "number": cell("6.", 2, "6. Разработка"),
                    "name": cell(
                        "Подготовка макета для печатных-буклетов",
                        2,
                        "6. Подготовка макета для печатных-буклетов услуга",
                    ),
                    "amount": cell("250", 2),
                }
            ],
        },
    )
    (item,) = result.work_items
    assert item.number.status == "grounded"
    assert item.name.status == "grounded"
