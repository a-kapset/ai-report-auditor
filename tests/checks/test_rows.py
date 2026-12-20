from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from auditor import checks
from auditor.checks import registry
from auditor.config import RuleConfig, Rules, load_rules
from auditor.models import (
    ActRow,
    Claim,
    FinTableRow,
    Kit,
    Link,
    ReportSection,
    Segment,
    Sourced,
    WorkItem,
)
from tests.factories import ITEM_NAME, absent, grounded, make_kit, rules_silent, ungrounded

FIXTURES = Path(__file__).parents[1] / "fixtures"
RULES_ON = load_rules(FIXTURES / "rules_on.yaml")
B02, B03 = "B02_rows", "B03_calculation"

BASE = make_kit()
CONTRACT = BASE.work_items[0].doc_id
ACT = BASE.act_rows[0].doc_id
FIN = BASE.fin_rows[0].doc_id
REPORT = BASE.sections[0].doc_id
UPD = "0000upd1"


def run(kit: Kit, *only: str, rules: Rules = RULES_ON) -> checks.CheckResult:
    isolated = rules.model_copy(deep=True)
    for check_id in registry.REGISTRY:
        if check_id not in (only or (B02, B03)):
            isolated.checks[check_id] = RuleConfig(mode="off")
    return checks.run(kit, isolated)


def value(raw: Any, doc_id: str) -> Sourced:
    if raw is None:
        return absent()
    if isinstance(raw, Sourced):
        return raw
    if isinstance(raw, str) and raw.replace(".", "").isdigit():
        return grounded(Decimal(raw), raw, doc_id=doc_id)
    return grounded(raw, doc_id=doc_id)


def item(
    number: str,
    *,
    name: str = ITEM_NAME,
    unit: str = "шт.",
    qty: str = "2",
    price: str = "1500.00",
    amount: str | None = None,
) -> WorkItem:
    amount = amount or str(Decimal(qty) * Decimal(price))
    return WorkItem(
        id=f"work_item:{CONTRACT}:{number}",
        doc_id=CONTRACT,
        page_from=1,
        page_to=1,
        evidence=None,
        number=grounded(number, f"п. {number}", doc_id=CONTRACT),
        name=grounded(name, doc_id=CONTRACT),
        unit=grounded(unit, doc_id=CONTRACT),
        qty=value(qty, CONTRACT),
        price=value(price, CONTRACT),
        amount=value(amount, CONTRACT),
    )


def act_row(
    number: str,
    *,
    doc_id: str = ACT,
    name: str = ITEM_NAME,
    unit: Any = "шт.",
    plan_qty: Any = "2",
    plan_amount: Any = "3000.00",
    fact_qty: Any = "2",
    fact_amount: Any = "3000.00",
    fact_amount_net: Any = None,
) -> ActRow:
    return ActRow(
        id=f"act_row:{doc_id}:{number}",
        doc_id=doc_id,
        page_from=1 if doc_id == UPD else 2,
        page_to=1 if doc_id == UPD else 2,
        evidence=None,
        number=grounded(number, f"строка {number}", doc_id=doc_id),
        name=grounded(name, doc_id=doc_id),
        unit=value(unit, doc_id),
        plan_qty=value(plan_qty, doc_id),
        plan_amount=value(plan_amount, doc_id),
        fact_qty=value(fact_qty, doc_id),
        price=absent(),
        fact_amount=value(fact_amount, doc_id),
        fact_amount_net=value(fact_amount_net, doc_id) if fact_amount_net else None,
    )


def fin_row(
    number: str,
    *,
    name: str = ITEM_NAME,
    unit: str = "шт.",
    qty_plan: Any = "2",
    qty_fact: Any = "2",
    plan_amount: Any = "3000.00",
    fact_amount: Any = "3000.00",
    accepted_amount: Any = "3000.00",
    amount_group: str | None = None,
    currency: str = "RUB",
) -> FinTableRow:
    return FinTableRow(
        id=f"fin_row:{FIN}:{number}",
        doc_id=FIN,
        page_from=1,
        page_to=1,
        evidence=None,
        number=grounded(number, f"ФО {number}", doc_id=FIN),
        name=grounded(name, doc_id=FIN),
        unit=grounded(unit, doc_id=FIN),
        qty_plan=value(qty_plan, FIN),
        qty_fact=value(qty_fact, FIN),
        plan_amount=value(plan_amount, FIN),
        fact_amount=value(fact_amount, FIN),
        accepted_amount=value(accepted_amount, FIN),
        amount_group=amount_group,
        currency=currency,
        doc_refs=[],
        pages=[],
        pages_raw=absent(),
    )


def section(*claims: tuple[str, str], number: str = "1") -> ReportSection:
    return ReportSection(
        id=f"section:{REPORT}:{number}",
        doc_id=REPORT,
        page_from=5,
        page_to=5,
        evidence=None,
        tz_number=grounded(number, doc_id=REPORT),
        title=grounded(ITEM_NAME, doc_id=REPORT),
        claims=[
            Claim(
                quantity=grounded(Decimal(qty), f"{qty} {subject}", doc_id=REPORT), subject=subject
            )
            for qty, subject in claims
        ],
        period_mentions=[],
        figure_ids=[],
    )


def link(kind: Any, left: str, right: str | None, score: float = 1.0) -> Link:
    return Link(kind=kind, left_id=left, right_id=right, method="number", score=score)


def build(
    items: list[WorkItem],
    acts: Sequence[ActRow] = (),
    fins: Sequence[FinTableRow] = (),
    sections: Sequence[ReportSection] = (),
    links: list[Link] | None = None,
    upd: bool = False,
) -> Kit:
    if links is None:
        links = [link("calc_act", i.id, a.id) for i, a in zip(items, acts, strict=False)]
        links += [link("calc_fin", i.id, f.id) for i, f in zip(items, fins, strict=False)]
        links += [
            link("section_workitem", s.id, i.id) for i, s in zip(items, sections, strict=False)
        ]
    segments = list(BASE.segments)
    if upd:
        segments.append(Segment(doc_id=UPD, kind="upd", primary_kind=None, page_from=1, page_to=2))
    return BASE.model_copy(
        update={
            "work_items": list(items),
            "act_rows": list(acts),
            "fin_rows": list(fins),
            "sections": list(sections),
            "links": links,
            "segments": segments,
        }
    )


def findings(result: checks.CheckResult) -> list[tuple[str, str]]:
    return [(found.check_id, found.message) for found in result.findings]


# --- Согласованные данные и нехватка данных ---


def test_consistent_kit_gives_no_records():
    """Согласованный комплект: записей нет."""
    result = run(make_kit())

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


def test_working_rules_put_checks_in_silent_mode():
    """В рабочих настройках обе проверки в режиме silent."""
    kit = build(
        [item("1")], [act_row("1", fact_qty="11", plan_qty="2")], [fin_row("1", qty_fact="6")]
    )

    result = run(kit, B02, rules=rules_silent())

    assert result.findings == []
    assert [found.check_id for found in result.silent] == [B02]


def test_without_links_b02_skipped_and_b03_reports_composition():
    """Без связей B02 пропущена с причиной, B03 пишет о составе строк каждого документа."""
    kit = build([item("1")], [act_row("1")], [fin_row("1")], links=[])

    result = run(kit)

    assert {(item.check_id, item.reason) for item in result.skipped} == {
        (B02, "нет связей между документами"),
    }
    assert sorted(found.message for found in result.findings) == [
        "Ни одна из 1 строк акта не сопоставлена с 1 позициями калькуляции: "
        "проверьте состав строк.",
        "Ни одна из 1 строк финансового отчёта не сопоставлена с 1 позициями калькуляции: "
        "проверьте состав строк.",
    ]


def test_ungrounded_values_are_not_compared():
    """Неподтверждённые и пустые значения не сверяются, проверки не падают."""
    kit = build(
        [item("1")],
        [act_row("1", fact_qty=ungrounded("11"), unit=ungrounded("усл. ед"), plan_qty=absent())],
        [fin_row("1", qty_fact="6")],
    )

    assert run(kit).findings == []


# --- B02 ---


def test_act_and_fin_quantity_mismatch_gives_record_with_both_sources():
    """Количество в акте и в ФО расходится: одна запись с обоими основаниями."""
    act, fin = act_row("1", fact_qty="11", plan_qty="2"), fin_row("1", qty_fact="6")
    kit = build([item("1")], [act], [fin])

    [found] = run(kit, B02).findings

    assert (
        found.message
        == "Количество по пункту 1 калькуляции расходится: в акте 11, в финансовом отчёте 6."
    )
    assert [side.evidence for side in found.compared] == [
        act.fact_qty.evidence,
        fin.qty_fact.evidence,
    ]
    assert [side.entity_id for side in found.compared] == [act.id, fin.id]
    assert found.norm is not None and found.norm.source == "inconsistency"
    assert (found.severity, found.bucket) == ("high", "findings")


def test_quantity_and_cost_mismatch_in_one_row_give_two_records():
    """Расхождение количества и стоимости одной строки даёт две записи."""
    act = act_row("1", fact_qty="11", fact_amount="302500.00")
    kit = build([item("1")], [act], [fin_row("1", qty_fact="6", plan_amount="165000.00")])

    messages = [message for _, message in findings(run(kit, B02))]

    assert messages == [
        "Количество по пункту 1 калькуляции расходится: в акте 11, в финансовом отчёте 6.",
        "Стоимость по пункту 1 калькуляции расходится: "
        "в акте 302 500,00, в финансовом отчёте 165 000,00.",
    ]


def test_old_fin_form_is_compared_with_calculation_column():
    """В старой форме ФО количество берётся из графы «Калькуляция»."""
    fin = fin_row("1", qty_plan="6", qty_fact=None)
    kit = build([item("1")], [act_row("1", fact_qty="11")], [fin])

    [found] = run(kit, B02).findings

    assert found.compared[1].label == "Количество в графе «Калькуляция» ФО, строка 1"
    assert found.compared[1].evidence == fin.qty_plan.evidence


def test_new_fin_form_ignores_calculation_column():
    """В новой форме ФО графа «Калькуляция» не сверяется: есть фактическое количество."""
    kit = build(
        [item("1")], [act_row("1", fact_qty="2")], [fin_row("1", qty_plan="6", qty_fact="2")]
    )

    assert run(kit, B02).findings == []


def test_act_cost_equal_to_fin_plan_with_lower_expenses_gives_no_record():
    """Стоимость акта равна плану ФО, фактические затраты меньше: записи нет."""
    fin = fin_row("1", plan_amount="3000.00", fact_amount="2500.00", accepted_amount="2500.00")
    kit = build([item("1")], [act_row("1", fact_amount="3000.00")], [fin])

    assert run(kit, B02).findings == []


def test_upd_row_matches_fin_plan_without_tax():
    """Строка УПД совпала с планом ФО стоимостью без налога: записи нет."""
    upd = act_row(
        "1",
        doc_id=UPD,
        plan_qty=None,
        plan_amount=None,
        fact_amount="3600.00",
        fact_amount_net="3000.00",
    )
    kit = build([item("1")], [upd], [fin_row("1")], upd=True)

    assert run(kit, B02).findings == []


def test_content_report_quantity_is_compared_with_fin():
    """Количество из текста СО сверяется с ФО."""
    report = section(("11", "рассылок"))
    kit = build(
        [item("1", name="Рассылка писем")],
        [act_row("1", name="Рассылка писем")],
        [fin_row("1", qty_fact="2")],
        [report],
    )

    [found] = run(kit, B02).findings

    assert found.message == (
        "Количество по пункту 1 калькуляции расходится: "
        "в содержательном отчёте 11 рассылок, в финансовом отчёте 2."
    )
    assert found.compared[0].evidence == report.claims[0].quantity.evidence
    assert found.compared[0].entity_id == report.id


def test_content_report_quantity_is_compared_with_act_without_fin():
    """Без ФО количество из СО сверяется с актом."""
    kit = build([item("1")], [act_row("1", fact_qty="2")], [], [section(("5", "материалов"))])

    [found] = run(kit, B02).findings

    assert "в содержательном отчёте 5 материалов, в акте 2" in found.message


def test_content_report_quantity_is_chosen_by_row_name():
    """Из нескольких количеств СО берётся то, что названо в наименовании строки."""
    report = section(("200", "участников"), ("11", "рассылок"))
    kit = build(
        [item("1", name="Рассылка писем")],
        [act_row("1", name="Рассылка писем")],
        [fin_row("1", qty_fact="2")],
        [report],
    )

    [found] = run(kit, B02).findings

    assert "11 рассылок" in found.message


def test_content_report_is_skipped_when_quantity_is_ambiguous():
    """Если количество СО выбрать нельзя, СО не сверяется."""
    report = section(("200", "участников"), ("11", "писем"))
    kit = build(
        [item("1", name="Подготовка буклета")],
        [act_row("1", name="Подготовка буклета")],
        [fin_row("1", qty_fact="2")],
        [report],
    )

    assert run(kit, B02).findings == []


def test_summary_row_is_skipped_by_b02():
    """Сводная строка в B02 не сверяется: её разбирает B03."""
    items = [item(str(n)) for n in range(1, 4)]
    summary = act_row("1", fact_qty="1", fact_amount="9000.00")
    links = [link("calc_act", i.id, summary.id) for i in items]
    links += [link("calc_fin", items[0].id, fin_row("1").id)]
    kit = build(items, [summary], [fin_row("1")], links=links)

    assert run(kit, B02).findings == []


def test_b02_confidence_is_the_weakest_link_score():
    """Уверенность записи B02 равна худшей оценке использованных связей."""
    act, fin = act_row("1", fact_qty="11"), fin_row("1", qty_fact="6")
    links = [
        link("calc_act", item("1").id, act.id, 0.9),
        link("calc_fin", item("1").id, fin.id, 0.7),
    ]
    kit = build([item("1")], [act], [fin], links=links)

    [found] = run(kit, B02).findings

    assert found.confidence == pytest.approx(0.7)


# --- B03: состав строк ---


def test_calculation_row_without_pair_in_monthly_act_gives_no_record():
    """Строка калькуляции без пары в месячном акте записи не даёт."""
    items = [item("1"), item("2"), item("3")]
    kit = build(items, [act_row("1")], [], links=[link("calc_act", items[0].id, act_row("1").id)])

    assert run(kit, B03).findings == []


def test_act_row_without_pair_in_calculation_gives_finding():
    """Строка акта без пары в калькуляции даёт замечание."""
    items = [item("1")]
    extra = act_row("7", name="Доставка")
    kit = build(
        items, [act_row("1"), extra], [], links=[link("calc_act", items[0].id, act_row("1").id)]
    )

    [found] = run(kit, B03).findings

    assert found.message == "Строки 7 «Доставка» акта нет в калькуляции."
    assert found.compared[0].entity_id == extra.id
    assert found.compared[1].evidence is None
    assert found.norm is not None and found.norm.source == "recommendations"


def test_document_without_calculation_links_gets_one_composition_record():
    """Без связей с калькуляцией строки акта не дают записей по строкам, только о составе."""
    kit = build(
        [item("1")],
        [act_row("7", name="Доставка")],
        [],
        links=[link("section_workitem", "section:x", item("1").id)],
    )

    assert [found.message for found in run(kit, B03).findings] == [
        "Ни одна из 1 строк акта не сопоставлена с 1 позициями калькуляции: проверьте состав строк."
    ]


@pytest.mark.parametrize("doc_id", [ACT, UPD])
def test_summary_rows_give_one_record_per_document(doc_id):
    """Сводные строки вместо пяти строк калькуляции дают одну запись на документ."""
    items = [item(str(n)) for n in range(1, 6)]
    summary = act_row("1", doc_id=doc_id, unit="усл. ед", plan_qty="1", fact_qty="1")
    other = act_row("2", doc_id=doc_id)
    links = [link("calc_act", i.id, summary.id) for i in items[:3]]
    links += [link("calc_act", i.id, other.id) for i in items[3:]]
    kit = build(items, [summary, other], [], links=links, upd=doc_id == UPD)

    [found] = run(kit, B03).findings

    assert "строка 1 стоит вместо 3 строк калькуляции (1, 2, 3)" in found.message
    assert "строка 2 стоит вместо 2 строк калькуляции (4, 5)" in found.message
    assert found.compared[0].entity_id == summary.id


# --- B03: наименования и единицы ---


def test_square_metre_spellings_match():
    """«м2», «кв.м.» и «м²» не расходятся."""
    kit = build([item("1", unit="м2")], [act_row("1", unit="кв.м.")], [fin_row("1", unit="м²")])

    assert run(kit, B03).findings == []


def test_unit_synonyms_match():
    """«шт» и «штука» совпадают по синонимам из настроек."""
    kit = build([item("1", unit="шт")], [act_row("1", unit="штука")], [])

    assert run(kit, B03).findings == []


def test_different_unit_gives_finding():
    """Другая единица измерения даёт замечание с обоими основаниями."""
    act = act_row("1", unit="усл. ед")
    kit = build([item("1", unit="м2")], [act], [])

    [found] = run(kit, B03).findings

    assert (
        found.message
        == "Строка 1 акта не повторяет калькуляцию: единица «усл. ед», в калькуляции «м2»."
    )
    assert [side.evidence for side in found.compared] == [
        act.unit.evidence,
        item("1", unit="м2").unit.evidence,
    ]


def test_names_with_different_letter_codes_mismatch():
    """Наименования с разными буквами-кодами (S и M) расходятся."""
    act = act_row("1", name="Письмо на шаблоне M")
    kit = build([item("1", name="Письмо на шаблоне S")], [act], [])

    [found] = run(kit, B03).findings

    assert (
        "наименование «Письмо на шаблоне M», в калькуляции «Письмо на шаблоне S»" in found.message
    )


def test_name_in_other_words_matches():
    """Наименование другими словами без противоречия в токенах не расходится."""
    kit = build(
        [item("1", name="Подготовка 5 статей")], [act_row("1", name="Подготовка пяти статей")], []
    )

    assert run(kit, B03).findings == []


# --- B03: количества, суммы и цена единицы ---


def test_monthly_act_with_lower_quantity_at_same_price_gives_no_record():
    """В месячном акте факт меньше калькуляции при той же цене единицы: записи нет."""
    kit = build([item("1")], [act_row("1", fact_qty="1", fact_amount="1500.00")], [])

    assert run(kit, B03).findings == []


def test_unit_price_in_act_fact_column_mismatch():
    """Цена единицы в фактической графе акта расходится с калькуляцией."""
    act = act_row("1", fact_qty="2", fact_amount="3200.00")
    kit = build([item("1")], [act], [])

    [found] = run(kit, B03).findings

    assert found.message == (
        "Строка 1 акта не повторяет калькуляцию: "
        "цена единицы 1 600,00 (3 200,00 / 2), в калькуляции 1 500,00."
    )
    assert found.norm is not None and found.norm.source == "inconsistency"


def test_kopeck_price_difference_within_tolerance_gives_no_record():
    """Копеечное расхождение в пределах допуска записи не даёт."""
    kit = build([item("1")], [act_row("1", fact_qty="2", fact_amount="3000.01")], [])

    assert run(kit, B03).findings == []


def test_price_from_rounded_division_matches():
    """Цена, равная округлённому частному суммы и количества, совпадает."""
    calc = item("1", qty="1000", price="0.33", amount="333.33")
    act = act_row("1", plan_qty="1000", plan_amount="333.33", fact_qty="1000", fact_amount="333.33")

    assert run(build([calc], [act], []), B03).findings == []


def test_single_act_plan_row_mismatch_gives_row_findings():
    """Расхождение плана акта на одной строке даёт замечания по строке."""
    items = [item("1"), item("2")]
    acts = [act_row("1", plan_qty="3", plan_amount="4500.00"), act_row("2")]
    kit = build(items, acts, [])

    found = run(kit, B03).findings

    assert [item.bucket for item in found] == ["findings", "findings"]
    assert [item.message for item in found] == [
        "Строка 1 акта не повторяет калькуляцию: количество по договору 3, в калькуляции 2.",
        "Строка 1 акта не повторяет калькуляцию: "
        "стоимость по договору 4 500,00, в калькуляции 3 000,00.",
    ]


def test_act_plan_mismatch_on_several_rows_gives_one_manual_record():
    """План акта расходится по нескольким строкам: одна запись «вручную»."""
    items = [item("1"), item("2"), item("3")]
    acts = [act_row("1", plan_qty="3"), act_row("2", plan_amount="3500.00"), act_row("3")]
    kit = build(items, acts, [])

    [found] = run(kit, B03).findings

    assert found.bucket == "manual"
    assert found.message == (
        "Плановые значения акта расходятся с калькуляцией по 2 строкам (1, 2): "
        "проверьте, не изменена ли калькуляция дополнительным соглашением "
        "и в той ли редакции составлен документ."
    )
    assert len(found.compared) == 4


def test_upd_row_matches_calculation_without_tax():
    """Строка УПД совпала с калькуляцией стоимостью без налога: записи нет."""
    upd = act_row(
        "1",
        doc_id=UPD,
        plan_qty=None,
        plan_amount=None,
        fact_amount="3600.00",
        fact_amount_net="3000.00",
    )
    kit = build([item("1")], [upd], [], upd=True)

    assert run(kit, B03).findings == []


def test_upd_row_cost_mismatch_gives_finding():
    """Стоимость строки УПД не совпала ни с налогом, ни без него: замечание."""
    upd = act_row(
        "1",
        doc_id=UPD,
        plan_qty=None,
        plan_amount=None,
        fact_amount="4200.00",
        fact_amount_net="3500.00",
    )
    kit = build([item("1")], [upd], [], upd=True)

    [found] = run(kit, B03).findings

    assert found.message == (
        "Строка 1 УПД не повторяет калькуляцию: стоимость 4 200,00, в калькуляции 3 000,00."
    )
    assert found.norm is not None and found.norm.source == "inconsistency"


def test_fin_unit_price_is_taken_from_plan_column():
    """Цена единицы в ФО берётся из плановой графы."""
    fin = fin_row("1", qty_plan="2", plan_amount="3400.00")
    kit = build([item("1")], [], [fin])

    [found] = run(kit, B03).findings

    assert "цена единицы 1 700,00 (3 400,00 / 2)" in found.message
    assert found.compared[0].evidence == fin.plan_amount.evidence


def test_five_rows_with_shared_fact_above_plan_give_no_records():
    """Пять строк с общей суммой факта больше плана записей не дают."""
    items = [item(str(n)) for n in range(1, 6)]
    fins = [
        fin_row(str(n), fact_amount="20000.00", accepted_amount="20000.00", amount_group="g1")
        for n in range(1, 6)
    ]
    acts = [act_row(str(n)) for n in range(1, 6)]

    assert run(build(items, acts, fins)).findings == []


def test_fact_not_in_roubles_gives_one_currency_finding():
    """Факт ФО не в рублях: одно замечание о валюте на документ."""
    items = [item(str(n)) for n in range(1, 6)]
    fins = [
        fin_row(str(n), fact_amount="300.00", accepted_amount=None, currency="CNY")
        for n in range(1, 6)
    ]

    [found] = run(build(items, [], fins), B03).findings

    assert found.message == (
        "Фактические суммы финансового отчёта указаны в валюте CNY, а калькуляция договора в RUB."
    )
    assert found.compared[0].evidence == fins[0].fact_amount.evidence


def test_roubles_written_differently_give_no_currency_finding():
    """Рубли, записанные как «руб.», замечания о валюте не дают."""
    kit = build([item("1")], [], [fin_row("1", currency="руб.")])

    assert run(kit, B03).findings == []


@pytest.mark.parametrize(
    "params",
    [
        {"many_rows": 1},
        {"many_rows": "2"},
        {"unit_synonyms": "шт"},
        {"tolerance": "abc"},
        {"tolerance": -1},
    ],
)
def test_invalid_b03_params_are_rejected(params):
    """Неверные параметры B03 отклоняются с ValueError."""
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[B03] = RuleConfig(mode="on", params=params)

    with pytest.raises(ValueError):
        run(build([item("1")], [act_row("1")], []), B03, rules=rules)


def _with_upd_header(kit: Kit, subtotal: str, vat: str, total: str) -> Kit:
    """Добавляет шапку УПД с итогом без налога, налогом и итогом с налогом."""
    from tests.factories import make_header

    header = make_header(
        "upd",
        Decimal(total),
        id=f"header:{UPD}:upd",
        doc_id=UPD,
        subtotal=grounded(Decimal(subtotal), doc_id=UPD),
        vat=grounded(Decimal(vat), doc_id=UPD),
    )
    header = header.model_copy(update={"total": grounded(Decimal(total), doc_id=UPD)})
    return kit.model_copy(update={"headers": [*kit.headers, header]})


def _upd_net_only(net: str) -> ActRow:
    """Строка УПД, где модель прочитала только стоимость без налога (в обе графы)."""
    row = act_row(
        "1", doc_id=UPD, plan_qty=None, plan_amount=None, fact_amount=net, fact_amount_net=net
    )

    row.page_from = row.page_to = 1
    return row


def test_upd_net_with_document_vat_matches_calculation():
    """Стоимость УПД без налога с налогом из итогов УПД равна калькуляции: записи нет."""
    kit = build([item("1", qty="2", price="1575.00")], [_upd_net_only("3000.00")], [], upd=True)
    kit = _with_upd_header(kit, "3000.00", "150.00", "3150.00")
    kit = kit.model_copy(
        update={
            "work_items": [
                kit.work_items[0].model_copy(
                    update={"amount": grounded(Decimal("3150.00"), doc_id=CONTRACT)}
                )
            ]
        }
    )

    assert run(kit, B03).findings == []


def test_upd_net_without_vat_in_totals_still_mismatches():
    """Без подтверждённого налога в итогах УПД стоимость без налога расходится: запись есть."""
    kit = build([item("1")], [_upd_net_only("2857.14")], [], upd=True)

    assert len(run(kit, B03).findings) == 1


def test_upd_net_with_vat_wrong_amount_still_mismatches():
    """Налог учтён, но и с ним сумма не сходится с калькуляцией: запись есть."""
    kit = build([item("1")], [_upd_net_only("2800.00")], [], upd=True)
    kit = _with_upd_header(kit, "2800.00", "140.00", "2940.00")

    assert len(run(kit, B03).findings) == 1


def test_upd_net_with_document_vat_matches_fin_plan():
    """Стоимость УПД без налога с налогом из итогов УПД совпала с планом ФО: записи нет."""
    kit = build([item("1")], [_upd_net_only("2857.14")], [fin_row("1")], upd=True)
    kit = _with_upd_header(kit, "2857.14", "142.86", "3000.00")

    assert run(kit, B02).findings == []


def test_upd_vat_not_adding_up_is_not_used():
    """Итоги УПД не складываются (без налога + налог ≠ всего): ставка не выводится, запись есть."""
    kit = build([item("1")], [_upd_net_only("2857.14")], [fin_row("1")], upd=True)
    kit = _with_upd_header(kit, "2857.14", "142.86", "3100.00")

    assert len(run(kit, B02).findings) == 1


def test_document_without_any_paired_row_gives_composition_record():
    """Ни одна строка УПД не сопоставлена с калькуляцией: одна запись о составе строк."""
    items = [item("1"), item("2", name="Доставка груза"), item("3", name="Монтаж стенда")]
    summary = act_row(
        "1", doc_id=UPD, name="Комплекс услуг", unit="усл. ед", plan_qty=None, plan_amount=None
    )
    kit = build(items, [summary], [], links=[], upd=True)

    messages = [found.message for found in run(kit, B03).findings]

    assert (
        "Ни одна из 1 строк УПД не сопоставлена с 3 позициями калькуляции: "
        "проверьте состав строк." in messages
    )


def test_unpaired_document_row_unit_missing_in_calculation():
    """Единица строки несопоставленного документа не встречается в калькуляции: запись."""
    summary = act_row(
        "1", doc_id=UPD, name="Комплекс услуг", unit="усл. ед", plan_qty=None, plan_amount=None
    )
    kit = build([item("1")], [summary], [], links=[], upd=True)

    messages = [found.message for found in run(kit, B03).findings]

    assert "Единица «усл. ед» строки 1 УПД не встречается в калькуляции." in messages


def test_fin_currency_reported_without_row_links():
    """Связей с калькуляцией нет, а факт ФО в юанях: запись о валюте всё равно есть."""
    fin = fin_row("1", name="Мероприятие", currency="CNY")
    kit = build([item("1")], [], [fin], links=[])

    messages = [found.message for found in run(kit, B03).findings]

    assert any("в валюте CNY" in message for message in messages)


def test_partly_paired_document_gives_no_composition_record():
    """Хотя бы одна строка документа сопоставлена: записи о составе документа нет."""
    items = [item("1"), item("2", name="Доставка груза")]
    acts = [act_row("1"), act_row("2", name="Монтаж стенда")]
    kit = build(items, acts, [], links=[link("calc_act", items[0].id, acts[0].id)])

    messages = [found.message for found in run(kit, B03).findings]

    assert not any(message.startswith("Ни одна из") for message in messages)


def test_no_calculation_no_composition_record():
    """Калькуляции нет: о составе строк судить не по чему, записей нет."""
    kit = build([], [act_row("1", doc_id=UPD)], [], links=[], upd=True)

    assert run(kit, B03).findings == []


def test_composition_record_goes_to_manual_list():
    """Запись о составе строк несопоставленного документа идёт в список «вручную»."""
    summary = act_row("1", doc_id=UPD, name="Комплекс услуг", plan_qty=None, plan_amount=None)
    kit = build([item("1"), item("2", name="Доставка груза")], [summary], [], links=[], upd=True)

    [found] = [f for f in run(kit, B03).findings if f.message.startswith("Ни одна из")]

    assert found.bucket == "manual"


def test_composition_record_id_does_not_depend_on_row_lines():
    """Отпечаток записи о составе не зависит от номеров строк и идентификатора строки документа."""
    from auditor.models import Evidence

    def kit_with(row_id: str, line: int) -> Kit:
        summary = act_row("1", doc_id=UPD, name="Комплекс услуг", plan_qty=None, plan_amount=None)
        evidence = Evidence(
            doc_id=UPD, page=2, quote="Комплекс услуг", channel="text", line_ids=[line]
        )
        summary = summary.model_copy(
            update={"id": row_id, "name": summary.name.model_copy(update={"evidence": evidence})}
        )
        return build(
            [item("1"), item("2", name="Доставка груза")], [summary], [], links=[], upd=True
        )

    def composition_id(kit: Kit) -> str | None:
        found = [f for f in run(kit, B03).findings if f.message.startswith("Ни одна из")]
        return found[0].id

    assert composition_id(kit_with("act_row:x:17.1", 17)) == composition_id(
        kit_with("act_row:x:21.1", 21)
    )


@pytest.mark.parametrize(("row_unit", "calc_unit"), [("месяц", "март месяц"), ("1 ед", "шт.")])
def test_unit_record_skipped_for_word_inside_calc_unit_or_digits(row_unit, calc_unit):
    """Единица, которая есть словом в единице калькуляции, или запись с цифрами записи не дают."""
    summary = act_row(
        "1", doc_id=UPD, name="Сводная", unit=row_unit, plan_qty=None, plan_amount=None
    )
    kit = build([item("1", unit=calc_unit)], [summary], [], links=[], upd=True)

    assert not any(f.message.startswith("Единица") for f in run(kit, B03).findings)


def test_currency_record_contract_side_has_no_evidence():
    """Сторона «валюта договора» берётся из настройки, без основания из калькуляции."""
    fin = fin_row("1", name="Мероприятие", currency="CNY")
    kit = build([item("1")], [], [fin], links=[])

    [found] = [f for f in run(kit, B03).findings if "в валюте CNY" in f.message]

    assert found.compared[1].evidence is None


def test_unpaired_row_record_goes_to_manual_list():
    """Строка документа без пары в калькуляции даёт запись в список «вручную»."""
    items = [item("1"), item("2", name="Доставка груза")]
    acts = [act_row("1"), act_row("7", name="Монтаж стенда")]
    kit = build(items, acts, [], links=[link("calc_act", items[0].id, acts[0].id)])

    [found] = [f for f in run(kit, B03).findings if "нет в калькуляции" in f.message]

    assert found.bucket == "manual"


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("target", "count"),
    [("200.00", 0), ("210.00", 0), ("210.01", 0), ("210.02", 1), ("220.50", 1)],
)
def test_upd_uses_printed_tax_bases(check, mode, target, count):
    """Налог не прибавляется к сумме из подтверждённой графы с НДС."""
    report_row = act_row("1", doc_id=UPD, fact_amount="210.00", fact_amount_net="200.00")
    kit = build(
        [item("1", amount=target).model_copy(update={"price": absent()})],
        [report_row],
        [fin_row("1", plan_amount=target)],
        upd=True,
    )
    kit = _with_upd_header(kit, "200.00", "10.00", "210.00")
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    result = run(kit, check, rules=rules)
    records = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    assert len(records) == count
    if records:
        other = kit.fin_rows[0].plan_amount if check == B02 else kit.work_items[0].amount
        assert [side.evidence for side in records[0].compared] == [
            report_row.fact_amount.evidence,
            other.evidence,
        ]


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("case", "count"),
    [
        ("only_net", 0),
        ("net_at_tolerance", 1),
        ("only_gross", 1),
        ("contradictory_header", 1),
        ("gross_header_label", 1),
        ("contradictory_rate", 1),
        ("unknown_rate", 0),
        ("explicit_deduction", 1),
        ("two_missing_gross", 1),
        ("only_one_missing_gross", 0),
        ("foreign_net", 1),
    ],
)
def test_upd_infers_gross_only_for_one_proven_row(check, mode, case, count):
    """Из итога следует только остаток единственной строки с известной базой нетто."""
    missing = _upd_net_only("200.00")
    missing.fact_amount = absent()
    target = "210.00"
    header = ("200.00", "10.00", "210.00")
    rows = [missing]
    if case == "only_gross":
        missing.fact_amount_net = None
        missing.fact_amount = grounded(Decimal("200.00"), doc_id=UPD)
    elif case == "net_at_tolerance":
        missing.fact_amount_net = grounded(Decimal("199.99"), doc_id=UPD)
    elif case == "contradictory_header":
        header = ("200.00", "10.00", "212.00")
    elif case in {"two_missing_gross", "only_one_missing_gross"}:
        rows.append(act_row("2", doc_id=UPD, fact_amount="315.00", fact_amount_net="300.00"))
        header = ("500.00", "25.00", "525.00")
        if case == "two_missing_gross":
            rows[1].fact_amount = absent()
    elif case == "foreign_net":
        missing.fact_amount = grounded(Decimal("200.00"), doc_id=UPD)
        missing.fact_amount_net = grounded(Decimal("200.00"), doc_id=CONTRACT)

    entries = [
        item("1", amount=target).model_copy(update={"price": absent()}),
        item("2", amount="300.00").model_copy(update={"price": absent()}),
    ][: len(rows)]
    finances = [fin_row("1", plan_amount=target), fin_row("2", plan_amount="300.00")][: len(rows)]
    for row in rows:
        row.page_from = row.page_to = 1
    kit = _with_upd_header(build(entries, rows, finances, upd=True), *header)
    if case == "gross_header_label":
        subtotal = kit.headers[-1].subtotal
        assert subtotal.evidence is not None
        subtotal.evidence.quote = "Всего с НДС 200.00"
    elif case == "contradictory_rate":
        kit.headers[-1].vat_rate = grounded(Decimal("20"), doc_id=UPD)
    elif case == "explicit_deduction":
        kit.headers[-1].deduction = grounded(Decimal("1.00"), doc_id=UPD)
    elif case == "unknown_rate":
        kit.headers[-1].vat_rate = ungrounded("5%", Decimal(5))

    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    seen = []
    for _ in range(2):
        out = run(kit, check, rules=rules)
        records = out.findings if mode == "on" else out.silent
        own = [record for record in records if record.compared[0].entity_id == missing.id]
        assert len(own) == count
        seen.append([record.id for record in own])
        kit.act_rows.reverse()
    assert seen[0] == seen[1]


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(("target_suffix", "count"), [(".01", 0), (".02", 1)])
def test_upd_tax_comparison_preserves_cents_in_large_amounts(check, mode, target_suffix, count):
    """Точный допуск на конечных больших значениях не зависит от контекста Decimal."""
    from decimal import localcontext

    gross = "21" + "0" * 25
    net = "2" + "0" * 26
    tax = "1" + "0" * 25
    row = act_row("1", doc_id=UPD, fact_qty="1", fact_amount=gross, fact_amount_net=net)
    target = gross + target_suffix
    with localcontext(prec=28) as context:
        kit = _with_upd_header(
            build(
                [item("1", qty="1", price=target, amount=target)],
                [row],
                [fin_row("1", qty_plan="1", qty_fact="1", plan_amount=target)],
                upd=True,
            ),
            net,
            tax,
            gross,
        )
        rules = RULES_ON.model_copy(deep=True)
        rules.checks[check].mode = mode
        result = run(kit, check, rules=rules)
        assert len(result.findings if mode == "on" else result.silent) == count
        assert context.prec == 28


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("foreign", ["document", "page"])
@pytest.mark.parametrize("column", ["fact_amount", "fact_amount_net"])
def test_upd_foreign_amount_cannot_explain_mismatch(check, mode, foreign, column):
    """Совпадает лишь сумма из чужого документа или со страницы вне строки."""
    row = act_row("1", doc_id=UPD, fact_amount="210.00", fact_amount_net="200.00")
    row.page_from = row.page_to = 1
    false_match = getattr(row, column)
    target = "220.50"
    false_match.value = Decimal(target)
    false_match.raw = target
    false_match.evidence.quote = target
    if foreign == "document":
        false_match.evidence.doc_id = CONTRACT
    else:
        false_match.evidence.page = 2
    other = row.fact_amount if column == "fact_amount_net" else row.fact_amount_net
    assert other is not None
    kit = build(
        [item("1", amount=target).model_copy(update={"price": absent()})],
        [row],
        [fin_row("1", plan_amount=target)],
        upd=True,
    )
    kit = _with_upd_header(kit, "200.00", "10.00", "210.00")
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    result = run(kit, check, rules=rules)
    [finding] = result.findings if mode == "on" else result.silent
    assert finding.compared[0].evidence == other.evidence
    assert finding.compared[0].entity_id == row.id


def test_act_cost_cannot_be_excused_by_an_upd_net_column():
    """В акте ФО сверяют с фактом, альтернативная база допускается только для УПД."""
    row = act_row("1", fact_amount="3150.00", fact_amount_net="3000.00")
    kit = build([item("1")], [row], [fin_row("1")])
    [finding] = run(kit, B02).findings
    assert finding.compared[0].evidence == row.fact_amount.evidence


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("deduction", ["zero", "nonzero", "unverified"])
def test_upd_residual_requires_no_deduction_or_confirmed_zero(check, deduction):
    """Только подтверждённый ноль равнозначен отсутствию вычета для остатка."""
    row = _upd_net_only("200.00")
    row.fact_amount = absent()
    kit = build(
        [item("1", amount="210.00").model_copy(update={"price": absent()})],
        [row],
        [fin_row("1", plan_amount="210.00")],
        upd=True,
    )
    kit = _with_upd_header(kit, "200.00", "10.00", "210.00")
    kit.headers[-1].deduction = {
        "zero": grounded(Decimal("0.00"), doc_id=UPD),
        "nonzero": grounded(Decimal("1.00"), doc_id=UPD),
        "unverified": ungrounded("0.00", Decimal("0.00")),
    }[deduction]
    assert len(run(kit, check).findings) == (0 if deduction == "zero" else 1)


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("target", "count"), [("336.00", 0), ("336.01", 0), ("336.02", 1), ("352.80", 1)]
)
def test_upd_repeated_net_column_uses_totals_once(check, mode, target, count):
    """Пять копий нетто, округление на копейку и две суммы для сверки с налогом."""
    amounts = ["320.00", "175.00", "115.00", "66.67", "323.34"]
    targets = [target, "175.00", "115.00", "70.00", "323.34"]
    rows = [
        act_row(str(i), doc_id=UPD, fact_amount=net, fact_amount_net=net)
        for i, net in enumerate(amounts, 1)
    ]
    entries = [
        item(str(i), amount=t).model_copy(update={"price": absent()})
        for i, t in enumerate(targets, 1)
    ]
    fins = [fin_row(str(i), plan_amount=t) for i, t in enumerate(targets, 1)]
    kit = _with_upd_header(build(entries, rows, fins, upd=True), "1000.00", "50.00", "1050.00")
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    for _ in range(2):
        out = run(kit, check, rules=rules)
        assert not out.skipped
        assert not (out.silent if mode == "on" else out.findings)
        found = out.findings if mode == "on" else out.silent
        assert len(found) == count
        if count:
            assert found[0].compared[0].entity_id == rows[0].id
        kit.act_rows.reverse()


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize(
    ("first", "second", "target", "count"),
    [
        ("210.00", "315.00", "220.50", 1),
        ("220.50", "315.00", "220.50", 1),
        ("220.50", "315.00", "210.00", 0),
        ("215.00", "310.00", "215.00", 0),
        ("215.00", "310.00", "210.00", 1),
        ("215.00", "310.01", "215.00", 0),
        ("215.00", "310.02", "215.00", 1),
        ("200.00", "310.00", "215.00", 0),
        ("200.00", "310.00", "210.00", 1),
    ],
)
def test_upd_column_total_and_single_residual(check, first, second, target, count):
    """Проверка колонки, разных ставок и приоритета остатка над средней ставкой."""
    rows = [
        act_row("1", doc_id=UPD, fact_amount=first, fact_amount_net="200.00"),
        act_row("2", doc_id=UPD, fact_amount=second, fact_amount_net="300.00"),
    ]
    entries = [
        item("1", amount=target).model_copy(update={"price": absent()}),
        item("2", amount="300.00").model_copy(update={"price": absent()}),
    ]
    fins = [fin_row("1", plan_amount=target), fin_row("2", plan_amount="300.00")]
    kit = _with_upd_header(build(entries, rows, fins, upd=True), "500.00", "25.00", "525.00")
    kit.headers[-1].vat_rate = grounded(Decimal("5.00"), doc_id=UPD)
    out = run(kit, check)
    assert not out.skipped
    assert len(out.findings) == count


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("case", ["bad_rate", "bad_net", "deduction", "missing_source"])
def test_upd_repeated_net_requires_consistent_basis(check, case):
    """Противоречивые либо неполные данные не подтверждают пересчёт по итогам."""
    rows = [
        _upd_net_only("200.00"),
        act_row("2", doc_id=UPD, fact_amount="300.00", fact_amount_net="300.00"),
    ]
    entries = [
        item("1", amount="210.00").model_copy(update={"price": absent()}),
        item("2", amount="300.00").model_copy(update={"price": absent()}),
    ]
    fins = [fin_row("1", plan_amount="210.00"), fin_row("2", plan_amount="300.00")]
    kit = _with_upd_header(build(entries, rows, fins, upd=True), "500.00", "25.00", "525.00")
    if case == "bad_rate":
        kit.headers[-1].vat_rate = grounded(Decimal("20"), doc_id=UPD)
    elif case == "bad_net":
        rows[1].fact_amount_net = grounded(Decimal("299.98"), doc_id=UPD)
    elif case == "deduction":
        kit.headers[-1].deduction = grounded(Decimal("5.00"), doc_id=UPD)
    else:
        rows[1].fact_amount_net = grounded(Decimal("300.00"), doc_id=CONTRACT)
    assert len(run(kit, check).findings) == 1


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("prerequisite", ["rate", "net"])
def test_upd_bad_gross_cannot_match_when_recalculation_is_unavailable(check, mode, prerequisite):
    """Полная неверная колонка не подтверждает совпадение даже без пересчёта."""
    rows = [
        act_row("1", doc_id=UPD, fact_amount="220.50", fact_amount_net="200.00"),
        act_row("2", doc_id=UPD, fact_amount="315.00", fact_amount_net="300.00"),
    ]
    entries = [
        item("1", amount="220.50").model_copy(update={"price": absent()}),
        item("2", amount="300.00").model_copy(update={"price": absent()}),
    ]
    kit = _with_upd_header(
        build(
            entries,
            rows,
            [fin_row("1", plan_amount="220.50"), fin_row("2", plan_amount="300.00")],
            upd=True,
        ),
        "500.00",
        "25.00",
        "525.00",
    )
    if prerequisite == "rate":
        kit.headers[-1].vat_rate = grounded(Decimal("20"), doc_id=UPD)
    else:
        rows[1].fact_amount_net = absent()
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    result = run(kit, check, rules=rules)
    assert not (result.silent if mode == "on" else result.findings)
    [finding] = result.findings if mode == "on" else result.silent
    assert finding.compared[0].entity_id == rows[0].id
    net = rows[0].fact_amount_net
    assert net is not None
    assert finding.compared[0].evidence == net.evidence


@pytest.mark.parametrize("check", [B02, B03])
def test_upd_repeated_net_recalculation_preserves_other_confirmed_gross(check):
    """Пересчёт двух копий нетто сохраняет разные ставки двух остальных строк."""
    printed = ["115.00", "105.00", "100.00", "100.00"]
    targets = ["115.00", "105.00", "110.00", "110.00"]
    rows = [
        act_row(str(i), doc_id=UPD, fact_amount=gross, fact_amount_net="100.00")
        for i, gross in enumerate(printed, 1)
    ]
    entries = [
        item(str(i), amount=target).model_copy(update={"price": absent()})
        for i, target in enumerate(targets, 1)
    ]
    fins = [fin_row(str(i), plan_amount=target) for i, target in enumerate(targets, 1)]
    kit = _with_upd_header(build(entries, rows, fins, upd=True), "400.00", "40.00", "440.00")
    assert not run(kit, check).findings


@pytest.mark.parametrize("check", [B02, B03])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("wrong_rate", [False, True])
def test_upd_disputed_gross_requires_consistent_replacement(check, mode, wrong_rate):
    """Копия нетто не подтверждает соседнее брутто при неверной ставке или остатке."""
    first = "220.50" if wrong_rate else "260.00"
    rows = [
        act_row("1", doc_id=UPD, fact_amount=first, fact_amount_net="200.00"),
        act_row("2", doc_id=UPD, fact_amount="300.00", fact_amount_net="300.00"),
    ]
    entries = [
        item("1", amount=first).model_copy(update={"price": absent()}),
        item("2", amount="300.00").model_copy(update={"price": absent()}),
    ]
    fins = [fin_row("1", plan_amount=first), fin_row("2", plan_amount="300.00")]
    kit = _with_upd_header(build(entries, rows, fins, upd=True), "500.00", "25.00", "525.00")
    if wrong_rate:
        kit.headers[-1].vat_rate = grounded(Decimal("20"), doc_id=UPD)
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check].mode = mode
    net = rows[0].fact_amount_net
    assert net is not None
    for _ in range(2):
        result = run(kit, check, rules=rules)
        assert not result.skipped
        assert not (result.silent if mode == "on" else result.findings)
        [finding] = result.findings if mode == "on" else result.silent
        assert finding.compared[0].entity_id == rows[0].id
        assert finding.compared[0].evidence == net.evidence
        kit.act_rows.reverse()
