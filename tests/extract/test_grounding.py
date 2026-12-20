from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path

import pytest

from auditor.extract import grounding
from auditor.extract.grounding import numbered_lines, verify
from auditor.models import BBox, DateRange, Evidence, Line, Page, Sourced, Word
from tests.factories import make_parsed_doc

locate_quote = partial(grounding.locate_quote, doc_id="synthetic")


def line(number: int, text: str, *, ocr: bool = False) -> Line:
    words = [
        Word(text=token, bbox=BBox(x0=i * 20, x1=i * 20 + 15, y0=number * 10, y1=number * 10 + 8))
        for i, token in enumerate(text.split())
    ]
    return Line(
        id=number,
        page=1,
        text=text,
        words=words,
        channel="ocr" if ocr else "text",
        bbox=BBox(x0=0, x1=160, y0=number * 10, y1=number * 10 + 8),
    )


def page(*lines: Line) -> Page:
    return Page(
        number=1,
        width=200,
        height=500,
        rotation=0,
        render_dpi=260,
        render_path=Path("page.png"),
        readable=True,
        has_text_layer=True,
        lines=list(lines),
        images=[],
    )


def test_prompt_keeps_sequential_numbering():
    """Промпт сохраняет сквозную нумерацию."""
    assert numbered_lines([line(17, "Первая"), line(23, "Вторая")]) == "L017: Первая\nL023: Вторая"


def test_bbox_covers_only_found_words():
    """Рамка охватывает только найденные слова."""
    found = locate_quote(page(line(3, "Пункт доставка груза оплачена")), "доставка груза", [3])
    assert found is not None
    assert found.bbox == BBox(x0=20, x1=55, y0=30, y1=38)
    assert found.line_ids == [3]


@pytest.mark.parametrize("quote", ["стоимость 87,55", "другой фрагмент"])
def test_changed_digit_or_invented_text_rejected(quote):
    """Изменённая цифра или вымышленный текст отклонены."""
    assert locate_quote(page(line(1, "стоимость 87,56")), quote, [1]) is None


def test_ocr_letter_error_keeps_source_quote():
    """Ошибка OCR в букве сохраняет исходную цитату."""
    doc = make_parsed_doc(["Титул"], images=[["перевозка груэа"]])
    text = "перевозка груза"
    result = verify(candidate(doc, text, text, text, ids=[2]), doc)
    assert result.status == "grounded"
    found = result.evidence
    assert found is not None
    assert found.quote == "перевозка груэа"
    assert found.channel == "ocr"


def test_amount_from_neighboring_entity_not_confirmed():
    """Сумма из соседней сущности не подтверждается."""
    doc = make_parsed_doc(["15,00", "22,00"])
    field = candidate(doc, Decimal("22"), "22,00", "22,00")
    assert verify(field, doc, scope=[1]).status == "ungrounded"


def test_shared_amount_between_rows_in_group_region():
    """Общая сумма между строками входит в область группы."""
    doc = make_parsed_doc(["Доставка", "22,00", "Упаковка"])
    field = candidate(doc, Decimal("22"), "22,00", "22,00")
    result = verify(field, doc, scope=range(1, 4))
    assert result.status == "grounded"
    assert result.evidence is not None
    assert result.evidence.line_ids == [2]


def test_equivalent_matches_are_ambiguous():
    """Равноценные совпадения считаются неоднозначными."""
    assert locate_quote(page(line(1, "итог итог")), "итог", [1]) is None


def test_exact_match_on_named_row_beats_neighbor():
    """Точное совпадение на названной строке важнее соседнего."""
    found = locate_quote(page(line(7, "доставка"), line(8, "доставка")), "доставка", [8])
    assert found is not None
    assert found.line_ids == [8]


def test_whole_page_search_requires_text_field():
    """Поиск по всей странице требует текстового поля."""
    source = page(line(1, "начало"), line(9, "назначение платежа"))
    assert locate_quote(source, "назначение платежа", [1]) is None
    assert locate_quote(source, "назначение платежа", [1], page_text=True) is not None


def test_quote_wrapped_to_next_line():
    """Цитата с переносом на следующую строку подтверждается."""
    found = locate_quote(
        page(line(1, "вид: морская"), line(2, "перевозка груза")), "морская перевозка", [1, 2]
    )
    assert found is not None
    assert found.line_ids == [1, 2]
    assert found.bbox == BBox(x0=0, x1=35, y0=10, y1=28)


def test_empty_region_excludes_even_named_row():
    """Пустая область исключает даже названную строку."""
    assert locate_quote(page(line(3, "итог")), "итог", [3], scope=[], page_text=True) is None


def test_search_does_not_merge_words_across_foreign_line():
    """Поиск не склеивает слова через чужую строку."""
    source = page(line(1, "обработка"), line(2, "чужая строка"), line(3, "груза"))
    assert locate_quote(source, "обработка груза", [1, 3], scope=[1, 3]) is None


def test_significant_amount_sign_change_rejected():
    """Существенное изменение знака суммы отклоняется."""
    assert locate_quote(page(line(1, "Начислено -3588,27")), "Начислено 3588,27", [1]) is None


def candidate(doc, value, raw, quote, ids=(1,), *, page=1):
    return Sourced(
        value=value,
        raw=raw,
        status="grounded",
        evidence=Evidence(
            doc_id=doc.doc_id, page=page, quote=quote, channel="text", line_ids=list(ids)
        ),
    )


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("357 941-62", Decimal("357941.62")),
        ("RMB 763,418.29", Decimal("763418.29")),
        ("2,5", Decimal("2.5")),
        ("03.07.25", date(2025, 7, 3)),
        ("с 1 марта 2025 по 3 марта 2025", DateRange(start=date(2025, 3, 1), end=date(2025, 3, 3))),
        ("№ ОЗ-012", "03-012"),
        ("кв.м.", "м²"),
    ],
)
def test_checks_value_against_quote_fragment(raw, value):
    """Значение сверяется с фрагментом цитаты."""
    quote = f"Поле: {raw}"
    doc = make_parsed_doc([quote])
    result = verify(candidate(doc, value, raw, quote), doc)
    assert result.status == "grounded"
    assert result.evidence is not None
    assert result.evidence.quote == quote
    assert result.evidence.bbox is not None


@pytest.mark.parametrize(
    ("text", "raw", "value"),
    [
        ("Всего 150,00", "150,00", Decimal("1500")),
        ("Оплата 1 500,00", "500,00", Decimal("500")),
        ("01.07.25", "01.07.25", date(2025, 7, 2)),
        ("№ А-001", "№ А-001", "A-01"),
        ("перевозка груза", "перевозка груза", "ремонт здания"),
    ],
)
def test_correct_quote_with_wrong_value_rejected(text, raw, value):
    """Верная цитата с неверным значением отклоняется."""
    doc = make_parsed_doc([text])
    original = candidate(doc, value, raw, text)
    result = verify(original, doc)
    assert (result.status, result.evidence, result.raw) == ("ungrounded", None, raw)
    assert original.status == "grounded"


def test_drops_truncated_quote_with_amount_tail():
    """Обрезанная цитата с хвостом суммы отбрасывается."""
    doc = make_parsed_doc(["Начислено 123 456,78"])
    assert verify(candidate(doc, Decimal("456.78"), "456,78", "456,78"), doc).status == "ungrounded"


def test_without_raw_uses_source_quote():
    """При отсутствии raw используется исходная цитата."""
    doc = make_parsed_doc(["80,00"])
    result = verify(candidate(doc, Decimal("800"), None, "80,00"), doc)
    assert (result.status, result.raw, result.evidence) == ("ungrounded", "80,00", None)


def test_period_defines_year_of_short_date():
    """Период определяет год короткой даты."""
    doc = make_parsed_doc(["Срок 15/12"])
    field = candidate(doc, date(2025, 12, 15), "15/12", "Срок 15/12")
    assert verify(field, doc).status == "ungrounded"
    period = DateRange(start=date(2025, 12, 1), end=date(2025, 12, 31))
    assert verify(field, doc, period=period).status == "grounded"


def test_text_search_reaches_rest_of_page():
    """Поиск текста доходит до остальной страницы."""
    doc = make_parsed_doc(["начало", "один", "два", "перевозка груза"])
    field = candidate(doc, "перевозка груза", "перевозка груза", "перевозка груза")
    assert verify(field, doc).status == "grounded"
    assert verify(field, doc, scope=[1, 2]).status == "ungrounded"


def test_number_not_searched_over_whole_page():
    """Номер не ищется по всей странице."""
    doc = make_parsed_doc(["начало", "один", "два", "№ ОЗ-012"])
    assert verify(candidate(doc, "03-012", "№ ОЗ-012", "№ ОЗ-012"), doc).status == "ungrounded"


def test_foreign_document_and_page_rejected():
    """Чужой документ и чужая страница отклоняются."""
    doc = make_parsed_doc(["оплата"], extra_pages=[["другое"]])
    field = candidate(doc, "оплата", "оплата", "оплата", page=2)
    assert verify(field, doc).status == "ungrounded"
    other = make_parsed_doc(["оплата"], name="other.pdf")
    assert verify(candidate(other, "оплата", "оплата", "оплата"), doc).status == "ungrounded"


@pytest.mark.parametrize(
    "field",
    [
        Sourced[str](value=None, raw=None, evidence=None, status="absent"),
        Sourced[str](value="текст", raw="текст", evidence=None, status="ungrounded"),
    ],
)
def test_status_without_evidence_kept(field):
    """Статус без основания сохраняется."""
    assert verify(field, make_parsed_doc(["текст"])) == field


def test_short_date_does_not_override_written_year():
    """Короткая дата не переопределяет написанный год."""
    doc = make_parsed_doc(["Срок 15 декабря 2023"])
    field = candidate(doc, date(2025, 12, 15), "15 декабря", "Срок 15 декабря 2023")
    period = DateRange(start=date(2025, 12, 1), end=date(2025, 12, 31))
    assert verify(field, doc, period=period).status == "ungrounded"


def test_number_part_with_missing_suffix_rejected():
    """Часть номера с пропущенным суффиксом отклоняется."""
    doc = make_parsed_doc(["Документ А-001/2"])
    field = candidate(doc, "А-001", "А-001", "Документ А-001/2")
    assert verify(field, doc).status == "ungrounded"


def test_checks_amount_with_empty_raw_and_signature_quote():
    """Сумма проверяется при пустом raw и цитате с подписью."""
    doc = make_parsed_doc(["Итого: 15 300,00"])
    field = candidate(doc, Decimal("15300"), None, "Итого: 15 300,00")
    assert verify(field, doc).status == "grounded"


def test_letters_only_number_requires_exact_match():
    """Номер из одних букв требует точного совпадения."""
    text = "Заявка ТЕСТИРОВАНИЕ"
    doc = make_parsed_doc([text])
    field = candidate(doc, "ТЕСТИРОВАПИЕ", "ТЕСТИРОВАНИЕ", text)
    assert verify(field, doc, identifier=True).status == "ungrounded"


@pytest.mark.parametrize("quote", ["Счёт № АБ 00123", "00123"])
@pytest.mark.parametrize("raw", ["00123", None])
def test_number_suffix_without_series_rejected(quote, raw):
    """Суффикс номера без серии отклоняется."""
    doc = make_parsed_doc(["Счёт № АБ 00123"])
    field = candidate(doc, "00123", raw, quote)
    assert verify(field, doc).status == "ungrounded"


def test_number_with_space_keeps_series():
    """Номер с пробелом сохраняет серию."""
    doc = make_parsed_doc(["Счёт № АБ 00123"])
    field = candidate(doc, "АБ00123", "АБ 00123", "Счёт № АБ 00123")
    assert verify(field, doc).status == "grounded"


def test_number_with_space_not_searched_on_far_line():
    """Номер с пробелом не ищется на дальней строке."""
    doc = make_parsed_doc(["Начало", "один", "два", "АБ 12345"])
    assert verify(candidate(doc, "АБ 12345", "АБ 12345", "АБ 12345"), doc).status == "ungrounded"


@pytest.mark.parametrize("raw", ["1,234", "1.234"])
def test_ambiguous_money_separator_rejected(raw):
    """Неоднозначный разделитель денежной суммы отклоняется."""
    quote = f"Итого {raw}"
    doc = make_parsed_doc([quote])
    assert verify(candidate(doc, Decimal("1.234"), raw, quote), doc).status == "ungrounded"


@pytest.mark.parametrize("part", ["16", "2025"])
@pytest.mark.parametrize("omit_raw", [True, False])
def test_day_and_year_in_date_do_not_confirm_amount(part, omit_raw):
    """День и год в дате не подтверждают сумму."""
    quote = "Дата 16 февраля 2025"
    doc = make_parsed_doc([quote])
    field = candidate(doc, Decimal(part), None if omit_raw else part, quote)
    assert verify(field, doc).status == "ungrounded"


@pytest.mark.parametrize("raw", ["НДС не облагается", None])
def test_vat_exemption_confirms_zero(raw):
    """Освобождение от НДС подтверждает ноль."""
    quote = "НДС не облагается"
    doc = make_parsed_doc([quote])
    result = verify(candidate(doc, Decimal(0), raw, quote), doc)
    assert result.status == "grounded"
    assert result.evidence is not None
    assert result.evidence.quote == quote


@pytest.mark.parametrize(
    ("quote", "amount"),
    [
        ("НДС не облагается", "12"),
        ("НДС облагается", "0"),
        ("НДС не облагается 12,00", "0"),
    ],
)
def test_wrong_vat_amount_rejected(quote, amount):
    """Ошибочная сумма НДС отклоняется."""
    doc = make_parsed_doc([quote])
    assert verify(candidate(doc, Decimal(amount), quote, quote), doc).status == "ungrounded"


def test_amount_right_of_another_amount_with_kopecks_not_merged():
    """Сумма справа от другой суммы с копейками не склеивается."""
    doc = make_parsed_doc(["Тариф 12,00 345,00"])
    field = candidate(doc, Decimal("345"), "345,00", "345,00")
    assert verify(field, doc).status == "grounded"


@pytest.mark.parametrize("quote", ["АБ 00123", "00123"])
def test_series_cannot_be_dropped_even_when_numero_sign_missing(quote):
    """Серию нельзя отбросить, даже когда знак номера пропущен."""
    doc = make_parsed_doc(["АБ 00123"])
    assert verify(candidate(doc, "00123", "00123", quote), doc).status == "ungrounded"


def test_abbreviation_before_amount_is_not_series():
    """Сокращение перед суммой не считается серией."""
    doc = make_parsed_doc(["ФО 25,00"])
    field = candidate(doc, Decimal("25"), "25,00", "25,00")
    assert verify(field, doc).status == "grounded"


@pytest.mark.parametrize("raw", ["30 ноября 2025", "«30» ноября 2025"])
def test_date_in_quotes_confirmed_with_or_without_quotes_in_raw(raw):
    """Дата «30» ноября в документе подтверждается и записью модели без кавычек."""
    doc = make_parsed_doc(["«30» ноября 2025 г., Москва"])
    quote = "«30» ноября 2025 г., Москва"

    result = verify(candidate(doc, date(2025, 11, 30), raw, quote), doc)

    assert result.status == "grounded"


def test_date_in_quotes_with_other_day_rejected():
    """Кавычки не ослабляют сверку: другой день в записи модели отклоняется."""
    doc = make_parsed_doc(["«30» ноября 2025 г., Москва"])
    quote = "«30» ноября 2025 г., Москва"

    result = verify(candidate(doc, date(2025, 11, 3), "3 ноября 2025", quote), doc)

    assert result.status == "ungrounded"


def test_number_in_quotes_still_checked_as_number():
    """Номер в кавычках сверяется как номер: чужая серия не подтверждается."""
    doc = make_parsed_doc(["по договору «М99-1-1» от 28.02.2025"])
    quote = "по договору «М99-1-1» от 28.02.2025"

    assert verify(candidate(doc, "M99-1-1", "М99-1-1", quote), doc, identifier=True).status == (
        "grounded"
    )
    assert verify(candidate(doc, "M99-1", "М99-1", quote), doc, identifier=True).status == (
        "ungrounded"
    )


def placed(number: int, *words: tuple[str, float]) -> Line:
    """Строка таблицы: слова стоят в заданных колонках."""
    boxes = [
        Word(text=text, bbox=BBox(x0=x0, x1=x0 + 6 * len(text), y0=number * 10, y1=number * 10 + 8))
        for text, x0 in words
    ]
    return Line(
        id=number,
        page=1,
        text=" ".join(text for text, _ in words),
        words=boxes,
        channel="text",
        bbox=BBox(x0=boxes[0].bbox.x0, x1=boxes[-1].bbox.x1, y0=number * 10, y1=number * 10 + 8),
    )


def test_name_wrapped_inside_table_cell_found():
    """Перенос внутри ячейки подтверждается, хотя между частями стоят другие колонки."""
    source = page(
        placed(
            1,
            ("1", 0),
            ("Монтаж", 20),
            ("3", 100),
            ("секции", 110),
            ("м2", 300),
            ("42", 330),
        ),
        placed(2, ("(павильон)", 20)),
    )
    found = locate_quote(source, "Монтаж 3 секции (павильон)", [1])
    assert found is not None
    assert found.line_ids == [1, 2]
    assert found.quote == "Монтаж 3 секции (павильон)"


def test_wrapped_cell_continuation_from_other_column_rejected():
    """Продолжение из другой колонки не считается переносом ячейки."""
    source = page(
        placed(1, ("1", 0), ("Монтаж", 20), ("секции", 110), ("м2", 300)),
        placed(2, ("(павильон)", 300)),
    )
    assert locate_quote(source, "Монтаж секции (павильон)", [1]) is None


def test_wrapped_cell_does_not_skip_foreign_line_in_column():
    """Перенос не перепрыгивает строку, у которой в той же колонке свой текст."""
    source = page(
        placed(1, ("Монтаж", 20), ("секции", 110), ("м2", 300)),
        placed(2, ("Аренда", 20)),
        placed(3, ("(павильон)", 20)),
    )
    assert locate_quote(source, "Монтаж секции (павильон)", [1, 3]) is None


def test_wrapped_cell_keeps_numbers_exact():
    """В перенесённом наименовании числа сверяются точно."""
    source = page(
        placed(1, ("Монтаж", 20), ("3", 100), ("секции", 110), ("м2", 300)),
        placed(2, ("(павильон)", 20)),
    )
    assert locate_quote(source, "Монтаж 4 секции (павильон)", [1]) is None


def test_verify_grounds_wrapped_row_name():
    """Наименование строки с переносом в ячейке получает статус grounded."""
    source = page(
        placed(1, ("2", 0), ("Монтаж", 20), ("3", 100), ("секции", 110), ("374", 300)),
        placed(2, ("(павильон)", 20)),
    )
    doc = make_parsed_doc(["заглушка"])
    doc = doc.model_copy(update={"pages": [source]})
    field = candidate(
        doc,
        "Монтаж 3 секции (павильон)",
        "Монтаж 3 секции (павильон)",
        "Монтаж 3 секции (павильон)",
    )
    assert verify(field, doc).status == "grounded"


def test_cell_centered_vertically_starts_line_above_number():
    """Ячейка по центру: начало наименования на строку выше номера позиции, продолжение в ней."""
    source = page(
        placed(1, ("Подготовка", 75), ("макета", 140), ("для", 190), ("печатных-", 214)),
        placed(2, ("6.", 53), ("буклетов", 75), ("услуга", 291), ("1", 354)),
    )
    found = locate_quote(source, "Подготовка макета для печатных-буклетов", [2])
    assert found is not None
    assert found.line_ids == [1, 2]


def test_raw_grounds_when_model_quote_mixes_lines():
    """Цитата склеила строки не по порядку: запись raw в названной строке подтверждается."""
    source = page(
        placed(1, ("Подготовка", 75), ("макета", 140)),
        placed(2, ("6.", 53), ("буклетов", 75), ("услуга", 291)),
    )
    doc = make_parsed_doc(["заглушка"]).model_copy(update={"pages": [source]})
    field = candidate(doc, "6.", "6.", "6. Разработка", ids=(2,))
    assert verify(field, doc, identifier=True).status == "grounded"


def test_raw_fallback_stays_in_named_lines():
    """Запасной поиск записи raw не уходит в соседние строки."""
    source = page(placed(1, ("6.", 53), ("Печать", 75)), placed(2, ("Доставка", 75)))
    doc = make_parsed_doc(["заглушка"]).model_copy(update={"pages": [source]})
    field = candidate(doc, "6.", "6.", "6. Доставка", ids=(2,))
    assert verify(field, doc, identifier=True).status == "ungrounded"


def test_raw_fallback_not_used_for_multiword_number():
    """Номер вместе с окружающими словами запасным поиском не подтверждается."""
    source = page(placed(1, ("дог.", 10), ("А-17", 40), ("от", 90), ("05.02.2026", 110)))
    doc = make_parsed_doc(["заглушка"]).model_copy(update={"pages": [source]})
    raw = "дог. А-17 от 05.02.2026"
    field = candidate(doc, "д0г.A-170t05.02.2026", raw, "Счёт дог. А-17", ids=(1,))
    assert verify(field, doc, identifier=True).status == "ungrounded"


def test_raw_fallback_not_used_for_amounts():
    """Сумма по записи raw без цитаты модели не подтверждается: разряды легко разорвать."""
    source = page(placed(1, ("312", 10), ("4", 40), ("567", 60), ("890,00", 90)))
    doc = make_parsed_doc(["заглушка"]).model_copy(update={"pages": [source]})
    field = candidate(doc, Decimal("4567"), "4 567", "Итого 4 567", ids=(1,))
    assert verify(field, doc).status == "ungrounded"
