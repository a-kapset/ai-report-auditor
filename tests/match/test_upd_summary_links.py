"""Сопоставление одной строки УПД с несколькими работами через публичный API."""

from decimal import Decimal

import pytest

from auditor import match
from auditor.models import ActRow, Kit, KitMeta, Segment, WorkItem, kit_id_for
from tests.factories import absent, found, make_parsed_doc, quoted, ungrounded

_ITEMS = (
    ("1", "Оформление стенда, разработка макета", "210.00"),
    ("2", "Оформление стенда, печать графики", "420.00"),
    ("3", "Оформление стенда, изготовление панелей", "630.00"),
    ("4", "Оформление стенда, доставка панелей", "840.00"),
    ("5", "Оформление стенда, монтаж панелей", "1050.00"),
)


def _upd_kit(
    number: str = "1",
    title: str = "Комплекс работ по оформлению стенда",
    gross: str = "3150.00",
    net: str = "3000.00",
    *,
    calculation_title: str = "Калькуляция с учётом НДС",
    items: tuple[tuple[str, str, str], ...] = _ITEMS,
    contract_terms: str | None = None,
    second_page: str | None = None,
) -> Kit:
    """Готовит учебный УПД и калькуляцию с ценами, включающими налог."""
    lines = [f"{n} {name} усл. {amount}" for n, name, amount in items]
    calc = make_parsed_doc(
        [calculation_title, *lines],
        name="calculation.pdf",
        extra_pages=[[contract_terms]] if contract_terms is not None else (),
    )
    work = [
        WorkItem(
            id=f"work_item:{calc.doc_id}:{n}",
            doc_id=calc.doc_id,
            page_from=1,
            page_to=1,
            evidence=found(calc, line),
            number=quoted(calc, n, line),
            name=quoted(calc, name, line),
            unit=quoted(calc, "усл.", line),
            qty=absent(),
            price=absent(),
            amount=quoted(calc, Decimal(amount), line),
        )
        for (n, name, amount), line in zip(items, lines, strict=True)
    ]
    text = f"{number} {title} усл. Без НДС {net} С НДС {gross}"
    upd = make_parsed_doc(
        [text], name="transfer.pdf", extra_pages=[[second_page]] if second_page is not None else ()
    )
    row = ActRow(
        id=f"act_row:{upd.doc_id}:1",
        doc_id=upd.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(upd, text),
        number=quoted(upd, number, text),
        name=quoted(upd, title, text),
        unit=quoted(upd, "усл.", text),
        plan_qty=absent(),
        plan_amount=absent(),
        fact_qty=absent(),
        price=absent(),
        fact_amount=quoted(upd, Decimal(gross), text),
        fact_amount_net=quoted(upd, Decimal(net), text),
    )
    return Kit(
        kit_id=kit_id_for([calc.doc_id, upd.doc_id]),
        documents=[calc, upd],
        segments=[
            Segment(
                doc_id=calc.doc_id, kind="calculation", page_from=1, page_to=1, primary_kind=None
            ),
            Segment(doc_id=upd.doc_id, kind="upd", page_from=1, page_to=1, primary_kind=None),
        ],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        work_items=work,
        act_rows=[row],
        fin_rows=[],
        headers=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


@pytest.mark.parametrize("number", ["1", "17"], ids=["number_collision", "own_number"])
@pytest.mark.parametrize("reverse", [False, True], ids=["original", "reversed"])
def test_upd_summary_links_all_five_items(number: str, reverse: bool):
    """Код формирует ровно пять связей с одной строкой УПД слева при обоих порядках."""
    kit = _upd_kit(number=number)
    if reverse:
        kit.work_items.reverse()
    expected = {("calc_act", "sum", kit.act_rows[0].id, item.id) for item in kit.work_items}

    links = match.link(kit)

    assert len(links) == 5
    assert {(link.kind, link.method, link.left_id, link.right_id) for link in links} == expected
    assert kit.links == []


def test_regular_item_beats_incidental_group():
    """У пятой работы та же сумма, что у второй и третьей вместе."""
    kit = _upd_kit("5", _ITEMS[4][1], "1050.00", "1000.00")
    (link,) = match.link(kit)
    assert (link.kind, link.method) == ("calc_act", "number")
    assert (link.left_id, link.right_id) == (kit.work_items[4].id, kit.act_rows[0].id)


def test_regular_item_is_not_replaced_by_total_if_amount_is_wrong():
    """При совпадении номера и названия ошибка суммы остаётся для B03."""
    kit = _upd_kit(title=_ITEMS[0][1])
    (link,) = match.link(kit)
    assert (link.method, link.left_id, link.right_id) == (
        "number",
        kit.work_items[0].id,
        kit.act_rows[0].id,
    )


@pytest.mark.parametrize("number", ["1", "17"])
def test_ambiguous_groups_are_not_linked(number: str):
    """Сумму 2100 дают три группы. Номер УПД не разрешает неоднозначность."""
    kit = _upd_kit(number=number, gross="2100.00", net="2000.00")
    assert match.link(kit) == []


@pytest.mark.parametrize("field", ["target", "component", "foreign_source"])
def test_unverified_amount_cannot_prove_a_group(field: str):
    """Неподтверждённой суммы и цитаты другого документа для группы недостаточно."""
    kit = _upd_kit()
    row = kit.act_rows[0]
    item = kit.work_items[0]
    if field == "target":
        row.fact_amount = ungrounded("3150.00", Decimal("3150.00"))
    elif field == "component":
        item.amount = ungrounded("210.00", Decimal("210.00"))
    else:
        assert row.fact_amount.evidence is not None
        row.fact_amount.evidence.doc_id = item.doc_id
    assert match.link(kit) == []


def test_one_kopeck_difference_is_not_a_summary_match():
    """Если сумма УПД больше полной калькуляции на копейку, группы нет."""
    kit = _upd_kit(number="17", gross="3150.01")
    assert match.link(kit) == []


def test_number_collision_cannot_replace_unresolved_summary():
    """Если сумма комплекса не сходится, номер сам по себе пары не даёт."""
    kit = _upd_kit(gross="3150.01")
    assert match.link(kit) == []


def test_matching_ordinary_name_preserves_amount_discrepancy_for_b03():
    """Наименование отдельной работы может начинаться со слова «комплекс»."""
    title = "Комплекс работ по оформлению стенда"
    kit = _upd_kit(title=title, items=(("1", title, "210.00"), *_ITEMS[1:]))
    (link,) = match.link(kit)
    assert (link.method, link.left_id, link.right_id) == (
        "number",
        kit.work_items[0].id,
        kit.act_rows[0].id,
    )


@pytest.mark.parametrize("heading", ["Калькуляция без НДС", "Калькуляция"])
def test_upd_gross_amount_requires_gross_basis_in_calculation(heading: str):
    """Сумма с НДС сопоставима с калькуляцией при установленной налоговой базе."""
    kit = _upd_kit(calculation_title=heading)
    assert match.link(kit) == []


def test_named_scope_excludes_unrelated_items_with_same_amount():
    """Работы другого вида исключаются до поиска по сумме."""
    items = (*_ITEMS, ("6", "Ремонт проекторов", "210.00"))
    kit = _upd_kit(items=items)
    links = match.link(kit)
    assert len(links) == 5
    assert {link.right_id for link in links} == {item.id for item in kit.work_items[:5]}
    assert all(link.method == "sum" for link in links)


def test_project_year_is_confirmed_by_the_calculation_heading():
    """Год общего проекта может стоять в заголовке калькуляции."""
    kit = _upd_kit(
        title="Комплекс услуг по участию в форуме Маяк 2029",
        calculation_title="Калькуляция с учётом НДС. Форум Маяк 2029",
    )
    assert [link.method for link in match.link(kit)] == ["sum"] * 5


def test_conflicting_code_in_summary_name_excludes_group():
    """Явный код в названии комплекса должен подтверждаться позициями."""
    items = tuple((number, f"{name} M", amount) for number, name, amount in _ITEMS)
    kit = _upd_kit(title="Комплекс работ по оформлению стенда S", items=items)
    assert match.link(kit) == []


def test_summary_logic_does_not_use_an_act_segment():
    """Акт сохраняет прежнюю схему связывания по номеру."""
    kit = _upd_kit()
    kit.segments[1].kind = "act"
    assert [link.method for link in match.link(kit)] == ["number"]


def test_unrelated_complex_with_same_amount_keeps_ordinary_link():
    """Сходная общая сумма не подтверждает принадлежность другому комплексу."""
    kit = _upd_kit(title="Комплекс услуг по обслуживанию здания")
    (link,) = match.link(kit)
    assert (link.method, link.left_id, link.right_id) == (
        "number",
        kit.work_items[0].id,
        kit.act_rows[0].id,
    )


@pytest.mark.parametrize(
    ("terms", "includes_vat"),
    [
        ("Цена договора включает НДС.", True),
        ("Цена настоящего договора включает в себя сумму НДС.", True),
        ("Цена договора не включает НДС.", False),
        ("Цена договора не включает в себя НДС.", False),
        ("Цена договора не включает сумму НДС.", False),
        ("Цена договора включает доставку, НДС не включён.", False),
        ("Цена договора включает доставку, НДС оплачивается отдельно.", False),
    ],
)
def test_vat_in_contract_price(terms: str, includes_vat: bool):
    """Без указания базы в калькуляции нужно явное включение НДС в цену договора."""
    kit = _upd_kit(calculation_title="Калькуляция", contract_terms=terms)
    kit.segments.append(
        Segment(
            doc_id=kit.documents[0].doc_id,
            kind="contract_body",
            page_from=2,
            page_to=2,
            primary_kind=None,
        )
    )
    assert [link.method for link in match.link(kit)] == (["sum"] * 5 if includes_vat else [])


@pytest.mark.parametrize("net", ["0.00", "-500.00"])
def test_invalid_net_amount_cannot_confirm_gross(net: str):
    """Нулевая и отрицательная базы не подтверждают сумму с налогом."""
    assert match.link(_upd_kit(net=net)) == []


@pytest.mark.parametrize(
    ("subject", "heading"),
    [
        ("фестивале Альфа в мае 2029", "Выставка Бета в мае 2029"),
        ("ярмарке Альфа в Москве в 2029 году", "Конкурс Бета в Москве в 2029 году"),
        ("форуме Северный Маяк 2029", "Выставка Северный Маяк 2029"),
        ("форуме Маяк 2029", "Маяк Форум 2029"),
    ],
)
def test_common_suffix_is_not_a_project(subject: str, heading: str):
    """Совпадение даты, места или последних слов не доказывает общий проект."""
    kit = _upd_kit(
        title=f"Комплекс услуг по участию в {subject}",
        calculation_title=f"Калькуляция с учётом НДС. {heading}",
    )
    assert match.link(kit) == []


@pytest.mark.parametrize("locative", ["форуме", "конференции"])
def test_locative_variation_preserves_project_name(locative: str):
    """Предлоги «в» и «на» при том же названии мероприятия сохраняют связь."""
    heading = f"Калькуляция с учётом НДС. Участие учебной группы в {locative} Маяк 2029"
    kit = _upd_kit(
        title=f"Комплекс услуг по участию учебной группы на {locative} Маяк 2029",
        calculation_title=heading,
    )
    assert [link.method for link in match.link(kit)] == ["sum"] * 5


@pytest.mark.parametrize("number", ["1", "17"])
def test_project_in_one_position_does_not_apply_to_other_items(number: str):
    """Упоминание проекта в одной работе не распространяется на остальные."""
    kit = _upd_kit(
        title="Комплекс услуг по участию в форуме Маяк 2029",
        number=number,
        items=(("1", "Регистрация на форум Маяк 2029", "210.00"), *_ITEMS[1:]),
    )
    first_id = kit.work_items[0].id
    kit.work_items.reverse()
    links = match.link(kit)
    # При совпадении номера и года остаётся обычное правило этапа 2.
    expected = [("number", first_id, kit.act_rows[0].id)] if number == "1" else []
    assert [(link.method, link.left_id, link.right_id) for link in links] == expected


@pytest.mark.parametrize("missing_segment", [False, True])
def test_unavailable_calculation_does_not_force_single_link(missing_segment: bool):
    """Номер распознанного комплекса не заменяет проверку его состава."""
    kit = _upd_kit()
    if missing_segment:
        del kit.segments[0]
    else:
        kit.documents[0].pages[0].readable = False
    assert match.link(kit) == []


@pytest.mark.parametrize("separate_act", [True, False])
def test_single_row_is_counted_within_upd_segment(separate_act: bool):
    """Отдельный акт в том же PDF не превращает УПД в двухстрочный."""
    text = "2 Дополнительная работа"
    kit = _upd_kit(second_page=text)
    doc = kit.documents[1]
    if separate_act:
        kit.segments.append(
            Segment(doc_id=doc.doc_id, kind="act", page_from=2, page_to=2, primary_kind=None)
        )
    else:
        kit.segments[1].page_to = 2
    second = kit.act_rows[0].model_copy(deep=True)
    second.id = f"act_row:{doc.doc_id}:2"
    second.page_from = second.page_to = 2
    second.evidence = found(doc, text, page=2)
    second.name = quoted(doc, "Дополнительная работа", text, page=2)
    second.number = quoted(doc, "2", text, page=2)
    second.unit = absent()
    second.fact_amount = absent()
    second.fact_amount_net = None
    kit.act_rows.append(second)

    links = match.link(kit)
    expected = {("number", kit.work_items[1].id, second.id)}
    if separate_act:
        expected.update(("sum", kit.act_rows[0].id, item.id) for item in kit.work_items)
    else:
        expected.add(("number", kit.work_items[0].id, kit.act_rows[0].id))
    assert len(links) == len(expected)
    assert {(link.method, link.left_id, link.right_id) for link in links} == expected
