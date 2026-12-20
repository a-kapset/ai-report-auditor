"""Проверяет группировку по подтверждённому плану в акте и ФО."""

from decimal import Decimal

import pytest

from auditor import match
from auditor.models import FinTableRow, Kit, kit_id_for
from tests.factories import absent, found, make_parsed_doc, quoted, ungrounded
from tests.match.test_upd_summary_links import _ITEMS, _upd_kit


def _planned_kit(kind: str, *, plan: str = "3150.00", title: str | None = None) -> Kit:
    """Отделяет диапазон пунктов и план в рублях от факта и зачёта."""
    name = title or "Оказание услуг по участию в форуме Маяк 2029"
    kit = _upd_kit(calculation_title="Калькуляция с учётом НДС. Форум Маяк 2029")
    report = make_parsed_doc(
        [f"1. 3.1–3.5 {name}", f"План {plan}", "Факт 45.00"], name="report.pdf"
    )
    scope = found(report, f"1. 3.1–3.5 {name}")
    kit.documents[1] = report
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    segment = kit.segments[1]
    segment.doc_id = report.doc_id
    plan_field = quoted(report, Decimal(plan), f"План {plan}")
    if kind == "calc_act":
        segment.kind = "act"
        row = kit.act_rows[0]
        row.id = f"act_row:{report.doc_id}:1"
        row.doc_id = report.doc_id
        row.evidence = scope
        row.number = quoted(report, "3.1–3.5", scope.quote)
        row.name = quoted(report, name, scope.quote)
        row.plan_amount = plan_field
        row.unit = absent()
        row.fact_amount = absent()
        row.fact_amount_net = None
    else:
        segment.kind = "fin_table"
        kit.act_rows.clear()
        kit.fin_rows = [
            FinTableRow(
                id=f"fin_row:{report.doc_id}:1",
                doc_id=report.doc_id,
                page_from=1,
                page_to=1,
                evidence=scope,
                number=quoted(report, "1.", scope.quote),
                name=quoted(report, name, scope.quote),
                unit=absent(),
                qty_plan=absent(),
                qty_fact=absent(),
                plan_amount=plan_field,
                fact_amount=quoted(report, Decimal("45"), "Факт 45.00"),
                accepted_amount=absent(),
                currency="CNY",
                doc_refs=[],
                pages=[],
                pages_raw=absent(),
            )
        ]
    return kit


@pytest.mark.parametrize("kind", ["calc_fin", "calc_act"])
@pytest.mark.parametrize("reverse", [False, True])
def test_planned_range_forms_one_group(kind: str, reverse: bool) -> None:
    """Ссылку на подпункты подтверждают проект и точная сумма плана."""
    kit = _planned_kit(kind)
    if reverse:
        kit.work_items.reverse()
    [row] = [*kit.act_rows, *kit.fin_rows]
    links = match.link(kit)
    assert len(links) == len(kit.work_items)
    assert {(link.kind, link.left_id, link.right_id, link.method) for link in links} == {
        (kind, row.id, item.id, "sum") for item in kit.work_items
    }


@pytest.mark.parametrize("kind", ["calc_fin", "calc_act"])
@pytest.mark.parametrize("bad", ["incomplete", "amount", "name", "duplicate", "wrong_basis"])
def test_unproven_plan_does_not_form_a_group(kind: str, bad: str) -> None:
    """Диапазон не разрешает подменять основание, название или сумму."""
    kit = _planned_kit(kind, plan="2100.00" if bad == "amount" else "3150.00")
    [row] = [*kit.act_rows, *kit.fin_rows]
    if bad == "incomplete":
        kit.work_items[-1].amount = ungrounded("1050.00", Decimal("1050.00"))
    elif bad == "name":
        row.name = ungrounded("Форум Маяк 2029")
    elif bad == "duplicate":
        duplicate = kit.work_items[1].model_copy(update={"id": "duplicate"})
        kit.work_items.append(duplicate)
    elif bad == "wrong_basis":
        row.plan_amount = ungrounded("3150.00", Decimal("3150.00"))
    assert all(link.method != "sum" for link in match.link(kit))


def test_incidental_plan_amount_keeps_regular_link() -> None:
    """Обычная строка с правильным названием сохраняется для сверки стоимости."""
    kit = _planned_kit("calc_fin", title=_ITEMS[0][1])
    [row] = kit.fin_rows
    row.number.value = "1"
    (link,) = match.link(kit)
    assert (link.method, link.left_id, link.right_id) == ("number", kit.work_items[0].id, row.id)


@pytest.mark.parametrize("kind", ["calc_fin", "calc_act"])
def test_unverified_range_title_does_not_link_to_first_item(kind: str) -> None:
    """Порядковая единица перед диапазоном не доказывает связь с первым пунктом."""
    kit = _planned_kit(kind)
    [row] = [*kit.act_rows, *kit.fin_rows]
    assert row.evidence is not None
    report = next(doc for doc in kit.documents if doc.doc_id == row.doc_id)
    row.number = quoted(report, "1", row.evidence.quote)
    row.name = ungrounded("Название не подтверждено")
    assert match.link(kit) == []
