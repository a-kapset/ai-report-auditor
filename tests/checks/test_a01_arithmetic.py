from decimal import Decimal, localcontext
from pathlib import Path
from typing import Literal

import pytest

from auditor import checks
from auditor.checks import registry
from auditor.config import RuleConfig, Rules, load_rules
from auditor.models import ActRow, BBox, Compared, Kit, Segment, Sourced, WorkItem, kit_id_for
from tests.factories import (
    absent,
    found,
    grounded,
    make_act_row,
    make_kit,
    make_parsed_doc,
    make_work_item,
    quoted,
    rules_silent,
    ungrounded,
)

CHECK_ID = "A01_arithmetic"
FIXTURES = Path(__file__).parents[1] / "fixtures"
RULES_ON = load_rules(FIXTURES / "rules_on.yaml")
NO_NORMS = {"old": {}, "new": {}}
ROW_CHECKS = ("B02_rows", "B03_calculation")
"""Сверки строк с калькуляцией: на комплектах A01 строки добавлены без связей, их не ждём."""


def without_row_checks(rules: Rules) -> Rules:
    isolated_rules = rules.model_copy(deep=True)
    for check_id in ROW_CHECKS:
        isolated_rules.checks[check_id] = RuleConfig(mode="off")
    return isolated_rules


def run_a01(kit: Kit, rules: Rules = RULES_ON) -> checks.CheckResult:
    isolated_rules = rules.model_copy(deep=True)
    for check_id in registry.REGISTRY:
        if check_id != CHECK_ID:
            isolated_rules.checks[check_id] = RuleConfig(mode="off")
    return checks.run(kit, isolated_rules, norms=NO_NORMS)


def monetary_row(qty: str, price: str, amount: str) -> ActRow:
    return make_act_row(
        fact_qty=grounded(Decimal(qty)),
        price=grounded(Decimal(price)),
        fact_amount=grounded(Decimal(amount)),
    )


def kit_with_row(row: ActRow) -> Kit:
    return make_kit().model_copy(update={"act_rows": [row]})


@pytest.mark.parametrize(
    ("qty", "price", "amount", "count"),
    [
        pytest.param("2", "50.00", "100.00", 0, id="exact-product"),
        pytest.param("2", "50.00", "120.00", 1, id="mismatch"),
        pytest.param("2", "50.00", "100.01", 0, id="inclusive-kopeck"),
        pytest.param("2", "50.00", "100.02", 1, id="outside-tolerance"),
        pytest.param("30", "3.33", "100.00", 0, id="inverse-price-rounding"),
        pytest.param("0", "50.00", "0.00", 0, id="zero-quantity-and-amount"),
        pytest.param("0", "50.00", "0.02", 1, id="zero-quantity-and-nonzero-amount"),
    ],
)
def test_row_arithmetic(qty: str, price: str, amount: str, count: int) -> None:
    """Арифметика строки проверяется."""
    result = run_a01(kit_with_row(monetary_row(qty, price, amount)))

    assert [item.check_id for item in result.findings] == [CHECK_ID] * count


@pytest.mark.parametrize(("price", "count"), [("3.01", 0), ("3.00", 1)])
def test_half_kopeck_is_rounded_half_up_first(price: str, count: int) -> None:
    # 30,05 / 10 = 3,005. Оба произведения отличаются от суммы больше допуска.
    """Половина копейки предварительно округляется по правилу half up."""
    result = run_a01(kit_with_row(monetary_row("10", price, "30.05")))

    assert [item.check_id for item in result.findings] == [CHECK_ID] * count


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("qty", "price", "amount", "count"),
    [
        pytest.param("1", "1.00", "1" + "0" * 26, 1, id="large-amount"),
        pytest.param("0.000000000000000001", "1.00", "100000000.00", 1, id="tiny-quantity"),
        pytest.param("10", "3.00", "30.04" + "9" * 25, 0, id="below-half-lower-price"),
        pytest.param("10", "3.01", "30.04" + "9" * 25, 1, id="below-half-upper-price"),
        pytest.param("2", "50", "100.01" + "0" * 28 + "1", 1, id="just-above-tolerance"),
    ],
)
def test_money_arithmetic_precision_through_registry(
    qty: str, price: str, amount: str, count: int, mode: Literal["on", "silent"]
) -> None:
    """Точность денежной арифметики сохраняется при прогоне через реестр."""
    kit = kit_with_row(monetary_row(qty, price, amount))
    rules = RULES_ON if mode == "on" else rules_silent()

    with localcontext(prec=28) as context:
        saved = context.copy()
        result = run_a01(kit, rules)

    assert [item.check_id for item in result.findings] == [CHECK_ID] * (
        count if mode == "on" else 0
    )
    assert [item.check_id for item in result.silent] == [CHECK_ID] * (
        count if mode == "silent" else 0
    )
    assert (context.prec, context.rounding, context.flags) == (
        saved.prec,
        saved.rounding,
        saved.flags,
    )


@pytest.mark.parametrize("field", ["price", "fact_qty", "fact_amount"])
@pytest.mark.parametrize("status", ["absent", "ungrounded", "ungrounded_with_value"])
def test_skips_row_without_confirmed_operand(field: str, status: str) -> None:
    """Строка без подтверждённого операнда пропускается."""
    if status == "absent":
        source = absent()
    else:
        source = ungrounded("120,00", Decimal("120.00") if status.endswith("with_value") else None)
    row = monetary_row("2", "50.00", "120.00").model_copy(update={field: source})

    result = run_a01(kit_with_row(row))

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


@pytest.mark.parametrize("net", [None, absent()], ids=["none", "absent"])
def test_without_net_amount_checks_row_amount(
    net: Sourced[Decimal] | None,
) -> None:
    """Без выделенной стоимости без налога проверяется стоимость строки."""
    row = monetary_row("2", "50.00", "120.00").model_copy(update={"fact_amount_net": net})

    [finding] = run_a01(kit_with_row(row)).findings

    assert finding.compared[0].evidence == row.fact_amount.evidence


@pytest.mark.parametrize("value", [None, Decimal("120.00")], ids=["empty", "with-value"])
def test_does_not_substitute_unconfirmed_net_amount(value: Decimal | None) -> None:
    """Неподтверждённая стоимость без налога не подменяется."""
    row = monetary_row("2", "50.00", "120.00").model_copy(
        update={"fact_amount_net": ungrounded("120,00", value)}
    )

    assert run_a01(kit_with_row(row)).findings == []


@pytest.mark.parametrize(("qty", "net"), [("2", "100.00"), ("0", "0.00")])
def test_uses_confirmed_net_amount_including_zero(qty: str, net: str) -> None:
    """Используется подтверждённая стоимость без налога, включая ноль."""
    row = monetary_row(qty, "50.00", "120.00").model_copy(
        update={"fact_amount_net": grounded(Decimal(net))}
    )

    assert run_a01(kit_with_row(row)).findings == []


def test_first_evidence_on_discrepancy_is_net_amount() -> None:
    """Первое основание при расхождении указывает на стоимость без налога."""
    net = grounded(Decimal("120.00"), "120,00 без налога")
    row = monetary_row("2", "50.00", "100.00").model_copy(update={"fact_amount_net": net})

    [finding] = run_a01(kit_with_row(row)).findings

    assert finding.compared[0].evidence == net.evidence


def test_row_money_tolerance_comes_from_settings() -> None:
    """Денежный допуск строки задаётся настройками."""
    kit = kit_with_row(monetary_row("2", "50.00", "100.02"))
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID] = RuleConfig(mode="on", params={"line_tolerance": "0.02"})

    assert len(run_a01(kit).findings) == 1
    assert run_a01(kit, rules).findings == []


@pytest.fixture
def documented_kit() -> Kit:
    lines = ("101 Монтаж 2 50,00 120,00", "102 Демонтаж 2 50,00 120,00")
    document = make_parsed_doc(["Учебный акт", *lines], name="synthetic-a01.pdf")
    rows = []
    for line in lines:
        number, name, qty, price, _ = line.split()
        rows.append(
            make_act_row(
                number,
                id=f"act_row:{document.doc_id}:{number}",
                doc_id=document.doc_id,
                evidence=found(document, line),
                name=quoted(document, name, name),
                fact_qty=quoted(document, Decimal("2"), f"{number} {name} {qty}"),
                price=quoted(document, Decimal("50.00"), f"{number} {name} {qty} {price}"),
                fact_amount=quoted(document, Decimal("120.00"), line),
            ).model_copy(update={"number": quoted(document, number, f"{number} {name}")})
        )
    kit = make_kit()
    documents = [*kit.documents, document]
    return kit.model_copy(
        update={
            "documents": documents,
            "kit_id": kit_id_for(doc.doc_id for doc in documents),
            "act_rows": rows,
        }
    )


def test_two_bad_rows_give_separate_findings(documented_kit: Kit) -> None:
    """Две ошибочные строки дают отдельные замечания."""
    first, second = run_a01(documented_kit).findings

    assert first.check_id == second.check_id == CHECK_ID
    assert first.id != second.id
    assert [item.compared[0].evidence for item in (first, second)] == [
        row.fact_amount.evidence for row in documented_kit.act_rows
    ]


def test_finding_keeps_quotes_of_amount_and_operands(documented_kit: Kit) -> None:
    """Замечание сохраняет цитаты суммы и операндов."""
    item = run_a01(documented_kit).findings[0]
    row = documented_kit.act_rows[0]

    assert item.compared == [
        Compared(
            label="Стоимость строки",
            value="120,00",
            evidence=row.fact_amount.evidence,
            entity_id=row.id,
        ),
        Compared(label="Расчётная стоимость", value="100,00", evidence=None, entity_id=None),
        Compared(label="Цена", value="50,00", evidence=row.price.evidence, entity_id=row.id),
        Compared(
            label="Фактическое количество",
            value="2",
            evidence=row.fact_qty.evidence,
            entity_id=row.id,
        ),
    ]
    assert [side.evidence.quote for side in item.compared if side.evidence] == [
        "101 Монтаж 2 50,00 120,00",
        "101 Монтаж 2 50,00",
        "101 Монтаж 2",
    ]


@pytest.mark.parametrize("kind", ["act", "upd", "calculation"])
@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("layout", "count", "physical_lines"),
    [("duplicate", 1, 1), ("shared-line", 2, 1), ("separate-lines", 2, 2)],
)
def test_registry_distinguishes_a01_items_by_id_and_keeps_evidence(
    kind: Literal["act", "upd", "calculation"],
    mode: Literal["on", "silent"],
    layout: str,
    count: int,
    physical_lines: int,
) -> None:
    """Реестр различает позиции A01 по id и сохраняет основания."""
    texts = ("101 Монтаж 2 50,00 120,00", "102 Выезд 2 50,00 120,00")
    lines = [" | ".join(texts)] if layout == "shared-line" else list(texts)
    doc = make_parsed_doc(lines, name=f"synthetic-a01-{kind}.pdf")
    base = make_kit()
    documents = [*base.documents, doc]
    segment = Segment(doc_id=doc.doc_id, kind=kind, primary_kind=None, page_from=1, page_to=1)
    is_work = kind == "calculation"
    row_field = "work_items" if is_work else "act_rows"
    rows: list[ActRow | WorkItem] = []
    for text in texts[:count]:
        number, name, *_ = text.split()
        quantity = quoted(doc, Decimal("2"), f"{number} {name} 2")
        amount = quoted(doc, Decimal("120.00"), text)
        entity_kind = "work_item" if is_work else "act_row"
        fields = {
            "id": f"{entity_kind}:{doc.doc_id}:{number}",
            "doc_id": doc.doc_id,
            "evidence": found(doc, text),
            "name": quoted(doc, name, name),
            "unit": absent(),
            "price": quoted(doc, Decimal("50.00"), f"{number} {name} 2 50,00"),
        }
        if is_work:
            row = make_work_item(number, qty=quantity, amount=amount, **fields)
        else:
            row = make_act_row(
                number,
                fact_qty=quantity,
                fact_amount=amount,
                plan_qty=absent(),
                plan_amount=absent(),
                **fields,
            )
        rows.append(row.model_copy(update={"number": quoted(doc, number, f"{number} {name}")}))
    input_rows = rows * 2 if layout == "duplicate" else rows
    kit = base.model_copy(
        update={
            "documents": documents,
            "kit_id": kit_id_for(doc.doc_id for doc in documents),
            "segments": [*base.segments, segment],
            "act_rows": [],
            "work_items": [],
            "labor_statements": [],
            "links": [],
            row_field: input_rows,
        }
    )
    assert len({tuple(row.evidence.line_ids) for row in rows if row.evidence}) == physical_lines

    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    reordered = kit.model_copy(update={row_field: list(reversed(input_rows))})

    output, inactive = (
        (result.findings, result.silent) if mode == "on" else (result.silent, result.findings)
    )
    assert (inactive, result.skipped) == ([], [])
    assert len(output) == len({item.id for item in output}) == count
    assert run_a01(reordered, rules) == result
    for item, row, quote in zip(output, rows, texts[:count], strict=True):
        assert item.check_id == CHECK_ID
        assert [side.value for side in item.compared] == ["120,00", "100,00", "50,00", "2"]
        assert [side.entity_id for side in item.compared] == [row.id, None, row.id, row.id]
        assert [side.evidence for side in item.compared] == [
            found(doc, quote),
            None,
            found(doc, quote.rsplit(" ", 1)[0]),
            found(doc, quote.rsplit(" ", 2)[0]),
        ]


def test_operand_with_whole_image_evidence_needs_manual_review() -> None:
    """Операнд с основанием на всё изображение требует ручной проверки."""
    row = monetary_row("2", "50.00", "120.00")
    evidence = row.price.evidence
    assert evidence is not None
    image = evidence.model_copy(
        update={"channel": "vlm", "bbox": BBox(x0=0, y0=0, x1=20, y1=20), "line_ids": []}
    )
    row = row.model_copy(update={"price": row.price.model_copy(update={"evidence": image})})

    [finding] = run_a01(kit_with_row(row)).findings

    assert finding.bucket == "manual"


def test_result_does_not_depend_on_row_order(documented_kit: Kit) -> None:
    """Результат не зависит от порядка строк."""
    expected = run_a01(documented_kit)
    reordered = documented_kit.model_copy(
        update={"act_rows": list(reversed(documented_kit.act_rows))}
    )

    assert len(expected.findings) == 2
    assert run_a01(reordered) == expected


@pytest.mark.parametrize(
    ("qty", "price", "amount"),
    [
        pytest.param("2.00", "50.00", "120.00", id="quantity-scale"),
        pytest.param("2", "50.000", "120.00", id="price-scale"),
        pytest.param("2", "50.00", "120", id="amount-scale"),
        pytest.param("2.00", "50.000", "120", id="all-scales"),
    ],
)
def test_fingerprint_and_finding_ignore_insignificant_zeros(
    documented_kit: Kit, qty: str, price: str, amount: str
) -> None:
    """Отпечаток и замечание не зависят от незначащих нулей."""
    original = documented_kit.act_rows[0]
    scaled = original.model_copy(
        update={
            "fact_qty": original.fact_qty.model_copy(update={"value": Decimal(qty)}),
            "price": original.price.model_copy(update={"value": Decimal(price)}),
            "fact_amount": original.fact_amount.model_copy(update={"value": Decimal(amount)}),
        }
    )
    updated_kit = documented_kit.model_copy(
        update={"act_rows": [scaled, *documented_kit.act_rows[1:]]}
    )

    assert run_a01(updated_kit) == run_a01(documented_kit)
    for field in ("fact_qty", "price", "fact_amount"):
        source, scaled_source = getattr(original, field), getattr(scaled, field)
        assert scaled_source.raw == source.raw
        assert scaled_source.evidence is source.evidence


def test_amount_format_keeps_significant_digits_after_kopecks() -> None:
    """Формат стоимости сохраняет значащие разряды после копеек."""
    row = monetary_row("2.123400", "50.0001200", "120.000100")

    [item] = run_a01(kit_with_row(row)).findings

    assert [side.value for side in item.compared] == [
        "120,0001",
        "106,170254808",
        "50,00012",
        "2,1234",
    ]


def test_act_and_upd_rows_are_not_required_for_all_of_a01() -> None:
    """Строки акта и УПД не обязательны для всего A01."""
    assert "act_rows" not in registry.REGISTRY[CHECK_ID].needs

    result = run_a01(make_kit().model_copy(update={"act_rows": []}))

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


@pytest.mark.parametrize("mode", ["on", "silent", "off"])
def test_registry_outputs_finding_according_to_mode(
    mode: Literal["on", "silent", "off"],
) -> None:
    """Реестр выводит замечание в соответствии с режимом."""
    rules = (rules_silent() if mode == "silent" else RULES_ON).model_copy(deep=True)
    if mode == "off":
        rules.checks[CHECK_ID] = RuleConfig(mode="off")
    assert rules.checks[CHECK_ID].mode == mode

    result = run_a01(kit_with_row(monetary_row("2", "50.00", "120.00")), rules)

    assert [item.check_id for item in result.findings] == ([CHECK_ID] if mode == "on" else [])
    assert [item.check_id for item in result.silent] == ([CHECK_ID] if mode == "silent" else [])


@pytest.mark.parametrize(
    ("name", "expected"), [("kit_min.json", []), ("kit_err.json", ["B01_totals"])]
)
@pytest.mark.parametrize("mode", ["on", "silent"])
def test_a01_and_b01_on_shared_fixtures(
    name: str, expected: list[str], mode: Literal["on", "silent"]
) -> None:
    """A01 и B01 работают на общих фикстурах."""
    rules = RULES_ON if mode == "on" else rules_silent()
    assert rules.checks[CHECK_ID].mode == rules.checks["B01_totals"].mode == mode
    kit = Kit.model_validate_json((FIXTURES / name).read_bytes())

    result = checks.run(kit, rules, norms=NO_NORMS)

    assert [item.check_id for item in result.findings] == (expected if mode == "on" else [])
    assert [item.check_id for item in result.silent] == (expected if mode == "silent" else [])
    assert result.skipped == []


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_large_amount_in_a01_does_not_break_b01(mode: Literal["on", "silent"]) -> None:
    """Крупная сумма в A01 не прерывает B01."""
    rules = without_row_checks(RULES_ON if mode == "on" else rules_silent())
    kit = make_kit(invoice_total=Decimal("3500.00")).model_copy(
        update={"act_rows": [monetary_row("1", "1.00", "1" + "0" * 26)]}
    )

    result = checks.run(kit, rules, norms=NO_NORMS)

    expected = [CHECK_ID, "B01_totals"]
    assert [item.check_id for item in result.findings] == (expected if mode == "on" else [])
    assert [item.check_id for item in result.silent] == (expected if mode == "silent" else [])
    assert result.skipped == []
