"""Тесты B09: правило меньшей суммы.

Базовая таблица: строка 1 с планом 3 000,00 и фактом 3 500,00 (к зачёту
3 000,00), строка 2 с планом 2 000,00 и фактом 1 500,00 (к зачёту 1 500,00).
Сумма фактов 5 000,00 равна итогу фактических затрат таблицы. Сумма меньших
4 500,00 равна итогу акта. Числа подобраны для тестов и посчитаны вручную;
случаи взяты из пояснения B09 в разделе 6 архитектуры.
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

from auditor import checks
from auditor.checks import registry
from auditor.config import RuleConfig, Rules, load_rules
from auditor.models import DocHeader, FinTableRow, Kit, Sourced
from tests.factories import ITEM_NAME, absent, grounded, make_kit, rules_silent, ungrounded

FIXTURES = Path(__file__).parents[1] / "fixtures"
RULES_ON = load_rules(FIXTURES / "rules_on.yaml")
CHECK_ID = "B09_min_rule"
ROW_NORM = "ft_col_11_min"
TOTAL_NORM = "act_sum_equals_accepted"

BASE = make_kit()
FIN = BASE.fin_rows[0].doc_id


def run(kit: Kit, rules: Rules = RULES_ON) -> checks.CheckResult:
    isolated = rules.model_copy(deep=True)
    for check_id in registry.REGISTRY:
        if check_id != CHECK_ID:
            isolated.checks[check_id] = RuleConfig(mode="off")
    return checks.run(kit, isolated)


def money(raw: Any, doc_id: str = FIN) -> Sourced:
    if raw is None:
        return absent()
    if isinstance(raw, Sourced):
        return raw
    return grounded(Decimal(raw), doc_id=doc_id)


def fin_row(
    number: str,
    plan: Any,
    fact: Any,
    accepted: Any = None,
    *,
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
        name=grounded(ITEM_NAME, doc_id=FIN),
        unit=grounded("шт.", doc_id=FIN),
        qty_plan=grounded(Decimal("1"), "1", doc_id=FIN),
        qty_fact=grounded(Decimal("1"), "1", doc_id=FIN),
        plan_amount=money(plan),
        fact_amount=money(fact),
        accepted_amount=money(accepted),
        amount_group=amount_group,
        currency=currency,
        doc_refs=[],
        pages=[],
        pages_raw=absent(),
    )


def header(kit: Kit, kind: str) -> DocHeader:
    return next(item for item in kit.headers if item.kind == kind)


def build(
    rows: list[FinTableRow],
    *,
    act_total: Any = "4500.00",
    fact_total: Any = "5000.00",
    fin_vat: Any = None,
    act_kind: str = "act",
    **act_fields: Any,
) -> Kit:
    """Комплект с финансовой таблицей `rows`, итогом ФО и итогом акта или УПД."""
    headers = []
    for item in BASE.headers:
        if item.kind == "act":
            update: dict[str, Any] = {"kind": act_kind, "total": money(act_total, item.doc_id)}
            update |= {name: money(raw, item.doc_id) for name, raw in act_fields.items()}
            item = item.model_copy(update=update)
        elif item.kind == "fin_report":
            item = item.model_copy(
                update={
                    "fact_total": money(fact_total, item.doc_id),
                    "vat": money(fin_vat, item.doc_id),
                    "total": absent(),
                }
            )
        headers.append(item)
    return BASE.model_copy(update={"fin_rows": rows, "headers": headers})


def base_rows(**first: Any) -> list[FinTableRow]:
    values = {"plan": "3000.00", "fact": "3500.00", "accepted": "3000.00"} | first
    return [fin_row("1", **values), fin_row("2", "2000.00", "1500.00", "1500.00")]


def old_form_rows() -> list[FinTableRow]:
    """Старая форма: столбца «принято к зачёту» нет."""
    return [fin_row("1", "3000.00", "3500.00"), fin_row("2", "2000.00", "1500.00")]


def ids(result: checks.CheckResult) -> list[str | None]:
    return [found.norm_key for found in result.findings]


# --- Согласованные данные ---


def test_consistent_kit_gives_no_records():
    """Общий согласованный комплект: записей нет."""
    result = run(make_kit())

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


def test_fact_above_plan_accepts_plan_without_finding():
    """Факт больше калькуляции, к зачёту принята калькуляция: замечания нет."""
    result = run(
        build(
            [fin_row("1", "3000.00", "3500.00", "3000.00")],
            act_total="3000.00",
            fact_total="3500.00",
        )
    )

    assert result.findings == []


def test_fact_below_plan_accepts_fact_without_finding():
    """Факт меньше калькуляции, к зачёту принят факт: замечания нет."""
    result = run(
        build(
            [fin_row("2", "2000.00", "1500.00", "1500.00")],
            act_total="1500.00",
            fact_total="1500.00",
        )
    )

    assert result.findings == []


def test_two_rows_with_lesser_amounts_and_matching_act_give_no_records():
    """Обе строки приняты по меньшей сумме, итог акта равен сумме меньших: записей нет."""
    result = run(build(base_rows()))

    assert (result.findings, result.skipped) == ([], [])


def test_old_form_act_total_equal_to_sum_of_lesser_gives_no_finding():
    """Старая форма, итог акта после вычета равен сумме меньших: замечания нет."""
    kit = build(old_form_rows(), subtotal="5000.00", deduction="500.00")

    assert run(kit).findings == []


def test_difference_within_tolerance_gives_no_finding():
    """Копеечное расхождение в пределах допуска 0,01 замечания не даёт."""
    kit = build(base_rows(accepted="3000.01"), act_total="4500.01")

    assert run(kit).findings == []


def test_vat_exempt_line_does_not_disable_check():
    """«НДС не облагается» (НДС 0) факт строк не меняет: проверка работает."""
    kit = build(base_rows(accepted="3500.00"), act_total="5000.00", fin_vat="0.00")

    assert ROW_NORM in ids(run(kit))


# --- Ошибка в строке ---


def test_larger_amount_accepted_gives_row_finding():
    """К зачёту принята большая из сумм: замечание по строке."""
    kit = build(base_rows(accepted="3500.00"))

    [found] = run(kit).findings

    row = kit.fin_rows[0]
    assert found.check_id == CHECK_ID
    assert found.norm_key == ROW_NORM
    assert found.severity == "medium"
    assert [side.value for side in found.compared] == ["3 500,00", "3 000,00"]
    assert found.compared[0].entity_id == row.id
    assert found.compared[0].evidence == row.accepted_amount.evidence
    assert found.compared[1].evidence == row.plan_amount.evidence


def test_larger_fact_accepted_instead_of_lesser_fact_points_to_fact():
    """Принят план, хотя факт меньше: второй стороной идёт факт строки."""
    kit = build(
        [
            fin_row("1", "3000.00", "3500.00", "3000.00"),
            fin_row("2", "2000.00", "1500.00", "2000.00"),
        ]
    )

    [found] = [item for item in run(kit).findings if item.norm_key == ROW_NORM]

    row = kit.fin_rows[1]
    assert [side.value for side in found.compared] == ["2 000,00", "1 500,00"]
    assert found.compared[1].evidence == row.fact_amount.evidence


def test_each_row_with_larger_amount_gives_own_finding():
    """Две строки приняты по большей сумме: два замечания по строкам."""
    kit = build(
        [
            fin_row("1", "3000.00", "3500.00", "3500.00"),
            fin_row("2", "2000.00", "1500.00", "2000.00"),
        ],
        act_total="4500.00",
    )

    rows = [item for item in run(kit).findings if item.norm_key == ROW_NORM]

    assert len(rows) == 2
    assert {item.compared[0].entity_id for item in rows} == {row.id for row in kit.fin_rows}


# --- Ошибка в итоге акта ---


def test_act_total_above_sum_of_lesser_gives_finding():
    """Итог акта больше суммы меньших: замечание по итогу."""
    kit = build(base_rows(), act_total="5000.00")

    [found] = run(kit).findings

    act = header(kit, "act")
    assert found.norm_key == TOTAL_NORM
    assert [side.value for side in found.compared] == [
        "5 000,00",
        "4 500,00",
        "3 000,00",
        "1 500,00",
    ]
    assert found.compared[0].entity_id == act.id
    assert found.compared[0].evidence == act.total.evidence


def test_sum_of_lesser_side_has_no_quote_and_rows_show_their_lesser():
    """Вычисленная сумма идёт без цитаты, за ней меньшие суммы строк с их цитатами."""
    kit = build(base_rows(), act_total="5000.00")

    [found] = run(kit).findings

    first, second = kit.fin_rows
    assert found.compared[1].evidence is None
    assert [side.entity_id for side in found.compared[2:]] == [first.id, second.id]
    assert [side.evidence for side in found.compared[2:]] == [
        first.plan_amount.evidence,
        second.fact_amount.evidence,
    ]


def test_act_total_below_sum_of_lesser_gives_finding():
    """Итог акта меньше суммы меньших: замечание по итогу."""
    kit = build(base_rows(), act_total="4000.00")

    [found] = run(kit).findings

    assert found.norm_key == TOTAL_NORM
    assert [side.value for side in found.compared[:2]] == ["4 000,00", "4 500,00"]


def test_old_form_act_total_above_sum_of_lesser_gives_finding():
    """Старая форма: итог акта равен сумме фактов, а не меньших, замечание есть."""
    kit = build(old_form_rows(), act_total="5000.00")

    [found] = run(kit).findings

    assert found.norm_key == TOTAL_NORM
    assert [side.value for side in found.compared[:2]] == ["5 000,00", "4 500,00"]


def test_upd_total_is_compared_like_act_total():
    """Итог УПД сверяется так же, как итог акта."""
    kit = build(base_rows(), act_total="5000.00", act_kind="upd")

    [found] = run(kit).findings

    assert found.norm_key == TOTAL_NORM
    assert found.compared[0].entity_id == header(kit, "upd").id


# --- Нехватка данных и пропуски ---


def test_kit_without_fin_rows_is_skipped():
    """Без строк финансовой таблицы проверка уходит в пропуски."""
    result = run(BASE.model_copy(update={"fin_rows": []}))

    assert result.findings == []
    assert [item.check_id for item in result.skipped] == [CHECK_ID]


def test_fact_in_other_currency_skips_row_and_total():
    """Факт в другой валюте: строка пропущена, сверки с итогом нет."""
    rows = [
        fin_row("1", "3000.00", "3500.00", "3500.00", currency="USD"),
        fin_row("2", "2000.00", "1500.00", "1500.00"),
    ]

    result = run(build(rows, act_total="9999.00"))

    assert result.findings == []


def test_ungrounded_value_skips_row_and_total():
    """Значение без подтверждённой цитаты: строка пропущена, сверки с итогом нет."""
    rows = [
        fin_row("1", "3000.00", ungrounded("3 500,00", Decimal("3500.00")), "3500.00"),
        fin_row("2", "2000.00", "1500.00", "1500.00"),
    ]

    result = run(build(rows, act_total="9999.00"))

    assert result.findings == []


def test_absent_plan_skips_total():
    """У строки нет плана: сверки с итогом нет."""
    rows = [fin_row("1", None, "3500.00", "3500.00"), fin_row("2", "2000.00", "1500.00", "1500.00")]

    result = run(build(rows, act_total="9999.00"))

    assert result.findings == []


def test_ungrounded_accepted_skips_only_row_part():
    """«Принято к зачёту» без цитаты: строка не сверяется, итог сверяется."""
    rows = base_rows(accepted=ungrounded("3 500,00", Decimal("3500.00")))

    result = run(build(rows, act_total="5000.00"))

    assert ids(result) == [TOTAL_NORM]


def test_sum_of_facts_not_equal_to_table_total_skips_total():
    """Сумма фактов строк не равна итогу таблицы: сверки с итогом нет."""
    result = run(build(base_rows(), act_total="9999.00", fact_total="7000.00"))

    assert result.findings == []


def test_absent_table_fact_total_skips_total():
    """Итога фактических затрат в таблице нет: полноту чтения не подтвердить, сверки нет."""
    result = run(build(base_rows(), act_total="9999.00", fact_total=None))

    assert result.findings == []


def test_sum_of_facts_not_equal_to_table_total_keeps_row_part():
    """Неполная таблица не отключает построчную часть."""
    kit = build(base_rows(accepted="3500.00"), act_total="9999.00", fact_total="7000.00")

    assert ids(run(kit)) == [ROW_NORM]


def test_absent_act_total_skips_total():
    """Итога акта нет: сверки с итогом нет."""
    result = run(build(base_rows(), act_total=None))

    assert result.findings == []


def test_vat_row_in_table_totals_skips_whole_check():
    """НДС в итогах таблицы отдельной строкой, факт без налога меньше плана, принят план:
    записи нет ни по строке, ни по итогу."""
    rows = [fin_row("1", "6000.00", "5000.00", "6000.00")]

    result = run(build(rows, act_total="6000.00", fact_total="5000.00", fin_vat="1000.00"))

    assert (result.findings, result.silent) == ([], [])


def test_rows_with_shared_amount_are_not_checked_by_row():
    """Строки с общей суммой построчно не сверяются, сверки с итогом нет."""
    rows = [
        fin_row("1", "3000.00", "5000.00", "5000.00", amount_group="g1"),
        fin_row("2", "2000.00", "5000.00", "5000.00", amount_group="g1"),
    ]

    result = run(build(rows, act_total="9999.00"))

    assert result.findings == []


def test_shared_amount_group_does_not_hide_other_rows():
    """Обычная строка рядом с группой общей суммы сверяется построчно."""
    rows = [
        fin_row("1", "3000.00", "5000.00", "5000.00", amount_group="g1"),
        fin_row("2", "3000.00", "5000.00", "5000.00", amount_group="g1"),
        fin_row("3", "2000.00", "1500.00", "2000.00"),
    ]

    result = run(build(rows, act_total="9999.00", fact_total="6500.00"))

    assert ids(result) == [ROW_NORM]
    assert result.findings[0].compared[0].entity_id == rows[2].id


def test_ungrounded_vat_in_table_totals_also_skips_whole_check():
    """НДС прочитан, но цитата не подтверждена: проверка всё равно пропускается целиком."""
    rows = [fin_row("1", "6000.00", "5000.00", "6000.00")]
    vat = ungrounded("1 000,00", Decimal("1000.00"))

    result = run(build(rows, act_total="6000.00", fact_total="5000.00", fin_vat=vat))

    assert (result.findings, result.silent) == ([], [])


def test_act_and_upd_together_skip_total():
    """В комплекте и акт, и УПД: неясно, какой итог сверять, сверки с итогом нет."""
    kit = build(base_rows(), act_total="9999.00")
    upd = header(kit, "act").model_copy(update={"id": "header:upd", "kind": "upd"})
    kit = kit.model_copy(update={"headers": [*kit.headers, upd]})

    assert run(kit).findings == []


def test_two_fin_tables_skip_total_but_keep_rows():
    """Две финансовые таблицы: сверки с итогом нет, строки сверяются."""
    other = fin_row("9", "2000.00", "1500.00", "2000.00").model_copy(
        update={"id": "fin_row:other:9", "doc_id": "other"}
    )
    kit = build([*base_rows(), other], act_total="9999.00")
    other_header = header(kit, "fin_report").model_copy(
        update={"id": "header:other:fin_report", "doc_id": "other"}
    )
    kit = kit.model_copy(update={"headers": [*kit.headers, other_header]})

    result = run(kit)

    assert ids(result) == [ROW_NORM]
    assert result.findings[0].compared[0].entity_id == other.id


def test_rows_without_fin_report_header_are_not_checked():
    """Шапки финансового отчёта нет: НДС не узнать, строки не сверяются, записей нет."""
    kit = build(base_rows(accepted="3500.00"), act_total="9999.00")
    kit = kit.model_copy(
        update={"headers": [item for item in kit.headers if item.kind != "fin_report"]}
    )

    assert run(kit).findings == []


# --- Рабочие настройки ---


def test_working_rules_put_check_in_silent_mode():
    """В рабочих настройках B09 в режиме silent."""
    kit = build(base_rows(accepted="3500.00"))

    result = run(kit, rules=rules_silent())

    assert result.findings == []
    assert [found.check_id for found in result.silent] == [CHECK_ID]
