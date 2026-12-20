"""Проверяет различие порядкового номера строки ФО и ссылки на пункт калькуляции."""

from decimal import Decimal

import pytest

from auditor import match
from auditor.models import BBox, FinTableRow, Kit, KitMeta, Segment, WorkItem, kit_id_for
from tests.factories import absent, found, make_parsed_doc, quoted, ungrounded

type _Table = tuple[tuple[str, str, str], ...]

_ITEMS: _Table = (
    ("1", "Перевозка оборудования", "100"),
    ("2", "Печать каталогов", "200"),
    ("3", "Аренда зала", "300"),
    ("4.1", "Установка светильников", "400"),
    ("5", "Проверка проводки", "500"),
    ("6.1", "Монтаж декораций", "600"),
    ("6.2", "Монтаж декораций", "700"),
)
_REPORT: _Table = (
    ("1", "Аренда зала", "100"),
    ("2", "Перевозка оборудования", "200"),
    ("3", "Установка светильников", "300"),
    ("4", "Печать каталогов", "400"),
    ("5", "Монтаж декораций", "600"),
)


def _kit(
    header: str = "№",
    rows: _Table = _REPORT,
    items: _Table = _ITEMS,
    *,
    filename: str = "fin.pdf",
    preamble: tuple[str, ...] = (),
    header_continuation: tuple[str, ...] = (),
) -> Kit:
    """Собирает оба документа до создания сущностей и оснований на их строки."""
    calc_lines = [f"{n} {name} {amount}" for n, name, amount in items]
    fin_lines = [f"{n} {name} {amount}" for n, name, amount in rows]
    calc = make_parsed_doc(["№ п. Наименование Стоимость", *calc_lines], name="calc.pdf")
    fin = make_parsed_doc(
        [
            *preamble,
            f"{header} Наименование Стоимость по калькуляции",
            *header_continuation,
            *fin_lines,
        ],
        name=filename,
    )
    work = [
        WorkItem(
            id=f"work_item:{calc.doc_id}:{i}",
            doc_id=calc.doc_id,
            page_from=1,
            page_to=1,
            evidence=found(calc, line),
            number=quoted(calc, n, line),
            name=quoted(calc, name, line),
            unit=absent(),
            qty=absent(),
            price=absent(),
            amount=quoted(calc, Decimal(amount), line),
        )
        for i, ((n, name, amount), line) in enumerate(zip(items, calc_lines, strict=True), 1)
    ]
    report = [
        FinTableRow(
            id=f"fin_row:{fin.doc_id}:{i}",
            doc_id=fin.doc_id,
            page_from=1,
            page_to=1,
            evidence=found(fin, line),
            number=quoted(fin, n, line),
            name=quoted(fin, name, line),
            unit=absent(),
            qty_plan=absent(),
            qty_fact=absent(),
            plan_amount=quoted(fin, Decimal(amount), line),
            fact_amount=absent(),
            accepted_amount=absent(),
            doc_refs=[],
            pages=[],
            pages_raw=absent(),
        )
        for i, ((n, name, amount), line) in enumerate(zip(rows, fin_lines, strict=True), 1)
    ]
    return Kit(
        kit_id=kit_id_for([calc.doc_id, fin.doc_id]),
        documents=[calc, fin],
        segments=[
            Segment(
                doc_id=calc.doc_id, kind="calculation", page_from=1, page_to=1, primary_kind=None
            ),
            Segment(doc_id=fin.doc_id, kind="fin_table", page_from=1, page_to=1, primary_kind=None),
        ],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        work_items=work,
        fin_rows=report,
        act_rows=[],
        headers=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


def _assert_links(kit: Kit, expected: set[tuple[str, str, str]]) -> None:
    """Проверяет обе стороны, способ связи, отсутствие дублей и сохранность комплекта."""
    before = kit.model_dump()
    links = match.link(kit)
    assert kit.model_dump() == before
    assert len(links) == len(expected)
    assert all(link.kind == "calc_fin" for link in links)
    assert {(link.left_id, link.right_id, link.method) for link in links} == expected


def _expected(kit: Kit) -> set[tuple[str, str, str]]:
    """В учебном ФО четыре разных работы и одна неоднозначная строка."""
    work, rows = kit.work_items, kit.fin_rows
    return {
        (work[2].id, rows[0].id, "lexical"),
        (work[0].id, rows[1].id, "lexical"),
        (work[3].id, rows[2].id, "lexical"),
        (work[1].id, rows[3].id, "lexical"),
    }


@pytest.mark.parametrize("header", ["№", "№ п/п"], ids=["neutral", "ordinal"])
@pytest.mark.parametrize("reverse", [False, True])
def test_ordinal_numbers_do_not_override_distinct_titles(header: str, reverse: bool):
    """Четыре точных названия подтверждают иной порядок. Сумма не устраняет дубль."""
    kit = _kit(header)
    expected = _expected(kit)
    if reverse:
        kit.work_items.reverse()
        kit.fin_rows.reverse()
    _assert_links(kit, expected)


@pytest.mark.parametrize("replacement", ["700", "999"])
def test_amount_does_not_break_a_title_tie(replacement: str):
    """Смена суммы не выбирает одну из двух одинаковых работ."""
    kit = _kit(rows=(*_REPORT[:4], ("5", "Монтаж декораций", replacement)))
    _assert_links(kit, _expected(kit))


@pytest.mark.parametrize(("left", "right"), [("S", "M"), ("5", "6"), ("B-12", "B-13")])
def test_hard_tokens_survive_ordinal_numbering(left: str, right: str):
    """Пропуск порядкового номера не снимает ограничений на коды и числа в названии."""
    items = (*_ITEMS, ("9", f"Оформление большого информационного стенда {left}", "800"))
    rows = (*_REPORT[:4], ("5", f"Оформление большого информационного стенда {right}", "800"))
    kit = _kit(items=items, rows=rows)
    _assert_links(kit, _expected(kit))


def test_unverified_title_cannot_fall_back_to_an_ordinal():
    """Для подтверждённой перенумерации недостоверное название не даёт пары по номеру."""
    kit = _kit()
    kit.fin_rows[4].name = ungrounded("Проверка проводки", "Проверка проводки")
    _assert_links(kit, _expected(kit))


def test_table_title_and_split_header():
    """Над названием графы может быть заголовок, а знак номера стоит на своей строке."""
    kit = _kit("", preamble=("Финансовый отчёт", "№"))
    _assert_links(kit, _expected(kit))


def test_explicit_calculation_reference_has_priority():
    """Явная ссылка на пункт калькуляции сохраняет обычное правило этапа 2."""
    kit = _kit("№ п. кальк.")
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def _positioned_header(kit: Kit) -> None:
    """Разводит номер, название и прочие графы в исходном текстовом слое ФО."""
    heading = next(line for line in kit.documents[1].pages[0].lines if "Наименование" in line.text)
    name_start = next(i for i, word in enumerate(heading.words) if word.text == "Наименование")
    for i, word in enumerate(heading.words):
        x = (12 if i < name_start else 55) + 12 * (i - min(i, name_start))
        word.bbox = BBox(x0=x, y0=10, x1=x + 11, y1=20)
    for row in kit.fin_rows:
        number, name = row.number.evidence, row.name.evidence
        assert number is not None and name is not None
        number.bbox = BBox(x0=12, y0=25, x1=20, y1=35)
        name.bbox = BBox(x0=50, y0=25, x1=115, y1=35)


@pytest.mark.parametrize("suffix", ["", "."], ids=["plain", "printed-dot"])
def test_empty_number_heading_allows_ordinal_numbers(suffix: str) -> None:
    """Пустая графа и подтверждённый физический ряд выявляют нумерацию ФО."""
    kit = _kit("", rows=tuple((n + suffix, name, amount) for n, name, amount in _REPORT))
    _positioned_header(kit)
    _assert_links(kit, _expected(kit))


def test_number_heading_in_adjacent_column_blocks_ordinal_numbers() -> None:
    """Слова «Номер пункта» слева от наименования исключают признак пустой графы."""
    kit = _kit("Номер пункта")
    _positioned_header(kit)
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def test_ordinal_value_must_be_present_on_its_source_line() -> None:
    """Подтверждение порядкового ряда требует напечатанного номера на каждой исходной строке."""
    kit = _kit()
    evidence = kit.fin_rows[-1].number.evidence
    assert evidence is not None and evidence.line_ids
    line = next(line for line in kit.documents[1].pages[0].lines if line.id == evidence.line_ids[0])
    line.text = line.text.removeprefix("5 ")
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def test_printed_dot_does_not_count_as_an_anchor_disagreement() -> None:
    """Разница в оформлении номера не доказывает иной порядок одинаковых работ."""
    kit = _kit(rows=tuple((n + ".", name, amount) for n, name, amount in _ITEMS[:3]))
    _assert_links(kit, set())


def test_single_mismatch_does_not_prove_ordinal_numbering():
    """Один спорный заголовок работы при обычной нумерации сохраняется для проверки."""
    kit = _kit(rows=(_REPORT[0], _ITEMS[1], _ITEMS[2]))
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in range(3)})


def test_two_transposed_titles_do_not_prove_ordinal_numbering():
    """В двух переставленных названиях недостаточно оснований для смены смысла номера."""
    kit = _kit(rows=(_ITEMS[0], ("2", "Аренда зала", "300"), ("3", "Печать каталогов", "200")))
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in range(3)})


def test_tied_support_does_not_change_number_semantics():
    """Когда только половина строк за иной порядок, сохраняются ссылки по номеру."""
    extras = (("4", "Ремонт проектора", "111"), ("6", "Охрана помещений", "222"))
    kit = _kit(rows=(*_REPORT[:3], extras[0], _ITEMS[4], extras[1]), items=(*_ITEMS, *extras))
    targets = (0, 1, 2, 7, 4, 8)
    _assert_links(
        kit,
        {
            (kit.work_items[target].id, kit.fin_rows[i].id, "number")
            for i, target in enumerate(targets)
        },
    )


def test_second_passing_candidate_prevents_lexical_link():
    """Двое кандидатов выше порога исключают выбор даже при одном точном совпадении."""
    title = "Подготовка рекламных материалов конференции"
    items = (*_ITEMS, ("9", title, "800"), ("10", f"{title} весной", "900"))
    kit = _kit(rows=(*_REPORT[:4], ("5", title, "800")), items=items)
    _assert_links(kit, _expected(kit))


def test_ordinal_scope_is_local_to_one_report():
    """Порядок строк одного отчёта не влияет на явные ссылки второго."""
    kit = _kit()
    expected = _expected(kit)
    other = _kit("№ п. кальк.", rows=(_REPORT[0],), filename="other.pdf")
    kit.documents.append(other.documents[1])
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.segments.append(other.segments[1])
    kit.fin_rows.extend(other.fin_rows)
    expected.add((kit.work_items[0].id, other.fin_rows[0].id, "number"))
    _assert_links(kit, expected)


@pytest.mark.parametrize("caption", ["Финансовый отчёт", "№ договора 101"])
@pytest.mark.parametrize("suffix", ["", "."], ids=["plain", "printed_dot"])
def test_preamble_above_table_does_not_fill_empty_number_column(caption: str, suffix: str):
    """Реквизиты над таблицей не попадают в ячейку рядом с «Наименованием»."""
    kit = _kit("", rows=tuple((n + suffix, t, a) for n, t, a in _REPORT), preamble=(caption,))
    _positioned_header(kit)
    for i, word in enumerate(kit.documents[1].pages[0].lines[0].words):
        word.bbox = BBox(x0=10 + 14 * i, y0=0, x1=23 + 14 * i, y1=6)
    _assert_links(kit, _expected(kit))


@pytest.mark.parametrize("header", ["Номер пункта калькуляции", "№ п. кальк."])
@pytest.mark.parametrize("dot_on_work", [False, True])
def test_explicit_point_numbers_ignore_one_trailing_dot(header: str, dot_on_work: bool):
    """Для прямой ссылки на пункт конечная точка допустима на любой стороне."""
    items = tuple((n + ("." if dot_on_work else ""), t, a) for n, t, a in _ITEMS[:6])
    rows = tuple((n + ("" if dot_on_work else "."), t, a) for n, t, a in _ITEMS[:6])
    kit = _kit(header, items=items, rows=rows)
    _assert_links(
        kit, {(w.id, r.id, "number") for w, r in zip(kit.work_items, kit.fin_rows, strict=True)}
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("07", "7."),
        ("7.01", "7.1."),
        ("7.1.3", "7.13."),
        ("7/1", "7/1."),
        ("A1", "A1."),
        ("1", "1.."),
    ],
)
def test_reference_retains_all_other_number_characters(left: str, right: str):
    """Нули, разделители, буквенные коды и повторные точки различают пункты."""
    kit = _kit(
        "Номер пункта калькуляции",
        items=((left, "Печать каталогов", "100"),),
        rows=((right, "Печать каталогов", "100"),),
    )
    _assert_links(kit, set())


def test_trailing_dot_does_not_mask_name_code_conflict():
    """Жёсткие токены наименования действуют и при равных номерах пунктов."""
    kit = _kit(
        "Номер пункта калькуляции",
        items=(("7.1.3", "Печать каталогов S", "100"),),
        rows=(("7.1.3.", "Печать каталогов M", "100"),),
    )
    _assert_links(kit, set())


def test_reference_collision_does_not_select_first_point():
    """Если после удаления точки две одинаковые работы имеют один номер, выбор неоднозначен."""
    kit = _kit(
        "Номер пункта калькуляции",
        items=(("1", "Доставка", "100"), ("1.", "Доставка", "200")),
        rows=(("1.", "Доставка", "200"),),
    )
    _assert_links(kit, set())
    kit.work_items.reverse()
    _assert_links(kit, set())


def test_unknown_number_heading_does_not_enable_dot_equivalence():
    """Без явной ссылки на калькуляцию точки не дают новых пар по порядковому номеру."""
    kit = _kit("Код", rows=tuple((n + ".", title, cost) for n, title, cost in _REPORT))
    _assert_links(kit, set())


def test_explicit_calculation_header_below_another_label_takes_priority():
    """Название графы текущей таблицы важнее похожей надписи выше неё."""
    kit = _kit("Номер пункта калькуляции", preamble=("№ Наименование",))
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def test_high_number_label_is_not_a_blank_cell():
    """В высокой шапке слова «Номер пункта» могут быть выше слова «Наименование»."""
    kit = _kit("Номер пункта")
    _positioned_header(kit)
    for word in kit.documents[1].pages[0].lines[0].words[:2]:
        word.bbox = BBox(x0=word.bbox.x0, y0=2, x1=word.bbox.x1, y1=9)
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def test_reference_scope_is_local_to_one_report():
    """Явный заголовок не разрешает убирать точки в соседнем отчёте."""
    rows = (("4.1.", "Установка светильников", "400"),)
    kit = _kit("Номер пункта калькуляции", rows=rows)
    other = _kit("Код", rows=rows, filename="other.pdf")
    kit.documents.append(other.documents[1])
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.segments.append(other.segments[1])
    kit.fin_rows.extend(other.fin_rows)
    expected = {(kit.work_items[3].id, kit.fin_rows[0].id, "number")}
    _assert_links(kit, expected)
    kit.fin_rows.reverse()
    _assert_links(kit, expected)


def test_unverified_number_does_not_disable_other_direct_references():
    """Один неподтверждённый номер не мешает остальным явным ссылкам на пункты."""
    rows = tuple((n + ".", t, a) for n, t, a in _ITEMS[:3])
    kit = _kit("Номер пункта калькуляции", rows=rows)
    kit.fin_rows[1].number = ungrounded("2.", "2.")
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 2)})


def test_incomplete_row_sequence_does_not_prove_ordinal_numbering():
    """Даже при большинстве точных названий ряд номеров нужно проверить целиком."""
    kit = _kit("№ п/п")
    kit.fin_rows[3].number = ungrounded("4", "4")
    _assert_links(kit, {(kit.work_items[i].id, kit.fin_rows[i].id, "number") for i in (0, 1, 2, 4)})


def test_second_name_column_does_not_hide_ordinal_heading():
    """В той же шапке «Наименование» может повторяться в другой графе."""
    kit = _kit("№ п/п Наименование работы")
    _assert_links(kit, _expected(kit))


def test_second_name_column_does_not_hide_point_heading():
    """Точка в номере явной ссылки допустима и при повторе слова «Наименование»."""
    kit = _kit(
        "Номер пункта калькуляции Наименование работы",
        rows=(("4.1.", "Установка светильников", "400"),),
    )
    _assert_links(kit, {(kit.work_items[3].id, kit.fin_rows[0].id, "number")})


@pytest.mark.parametrize("split_lines", [False, True], ids=["one_line", "several_lines"])
@pytest.mark.parametrize("same_column", [False, True], ids=["other_column", "number_column"])
@pytest.mark.parametrize(
    ("first", "last", "valid"),
    [("Калькуляц", "ии", True), ("Калькуля", "ции", True), ("Калькуляц", "ия", False)],
    ids=["last_two", "last_three", "different_word"],
)
def test_wrapped_point_heading_uses_words_from_the_number_column(
    split_lines: bool, same_column: bool, first: str, last: str, valid: bool
) -> None:
    """Обе части должны образовать слово «Калькуляции» внутри графы номера."""
    kit = _kit(
        "" if split_lines else f"Номер пункта {first}",
        preamble=("Номер Дата", "пункта Единица", first) if split_lines else (),
        header_continuation=(last, "1 2"),
        rows=(("4.1.", "Установка светильников", "400"),),
    )
    _positioned_header(kit)
    locations = {
        "Номер": (12, 10, 32, 18),
        "пункта": (12, 18, 34, 26),
        first: (11, 26, 40, 34),
        "Наименование": (55, 29, 110, 37),
        last: (15, 34, 26, 42) if same_column else (80, 34, 91, 42),
    }
    for line in kit.documents[1].pages[0].lines:
        for word in line.words:
            if word.text in locations:
                x0, y0, x1, y1 = locations[word.text]
                word.bbox = BBox(x0=x0, y0=y0, x1=x1, y1=y1)
    row = kit.fin_rows[0]
    assert row.number.evidence is not None and row.name.evidence is not None
    row.number.evidence.bbox = BBox(x0=12, y0=55, x1=22, y1=64)
    row.name.evidence.bbox = BBox(x0=50, y0=55, x1=115, y1=72)
    expected = {(kit.work_items[3].id, row.id, "number")} if same_column and valid else set()
    _assert_links(kit, expected)
