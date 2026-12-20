from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import BaseModel

from auditor import checks
from auditor.config import RuleConfig
from auditor.models import (
    ActRow,
    Evidence,
    Kit,
    LaborRow,
    LaborStatement,
    ParsedDocument,
    PrimaryDoc,
    Segment,
    Sourced,
    WorkItem,
    kit_id_for,
)
from tests.checks.test_a01_arithmetic import (
    CHECK_ID,
    NO_NORMS,
    RULES_ON,
    run_a01,
    without_row_checks,
)
from tests.factories import (
    absent,
    found,
    grounded,
    make_kit,
    make_parsed_doc,
    make_work_item,
    quoted,
    rules_silent,
    ungrounded,
)

RowKind = Literal["work", "labor"]
Operand = Literal["price", "quantity", "amount"]
KINDS = ("work", "labor")
ERROR_LINES = ("101 Монтаж 2 50,00 120,00", "102 Выезд 2 50,00 120,00")


def only_rows(
    kind: RowKind,
    price: Sourced[Decimal],
    quantity: Sourced[Decimal],
    amount: Sourced[Decimal],
) -> Kit:
    kit = make_kit()
    if kind == "work":
        work = make_work_item(price=price, qty=quantity, amount=amount)
        return kit.model_copy(update={"act_rows": [], "work_items": [work], "labor_statements": []})
    labor = LaborRow(rate=price, hours=quantity, amount=amount)
    statement = kit.labor_statements[0].model_copy(update={"rows": [labor]})
    return kit.model_copy(
        update={"act_rows": [], "work_items": [], "labor_statements": [statement]}
    )


def number(raw: str) -> Sourced[Decimal]:
    return grounded(Decimal(raw), raw=raw.replace(".", ","))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("price", "quantity", "amount", "count"),
    [
        pytest.param("50", "2", "100", 0, id="exact"),
        pytest.param("50", "2", "120", 1, id="mismatch"),
        pytest.param("50", "2", "100.01", 0, id="inclusive-tolerance"),
        pytest.param("50", "2", "100.02", 1, id="outside-tolerance"),
        pytest.param("40", "2.125", "85", 0, id="fractional"),
        pytest.param("40", "2.125", "85.02", 1, id="fractional-mismatch"),
        pytest.param("50", "0", "0", 0, id="zero-quantity-and-amount"),
        pytest.param("50", "0", "0.02", 1, id="zero-quantity-with-nonzero-amount"),
        pytest.param("0", "2.125", "0", 0, id="zero-unit-price"),
        pytest.param("1", "1E-18", "100000000.00", 1, id="small-quantity"),
    ],
)
def test_product_in_calc_and_statement(
    kind: RowKind, price: str, quantity: str, amount: str, count: int
) -> None:
    """Произведение в калькуляции и справке сверяется."""
    kit = only_rows(kind, number(price), number(quantity), number(amount))

    result = run_a01(kit)

    assert [item.check_id for item in result.findings] == [CHECK_ID] * count
    assert (result.silent, result.skipped) == ([], [])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("operand", ["price", "quantity", "amount"])
@pytest.mark.parametrize("status", ["absent", "ungrounded"])
def test_calculation_needs_three_confirmed_operands(
    kind: RowKind, operand: Operand, status: str
) -> None:
    """Для расчёта нужны три подтверждённых операнда."""
    fields = {"price": number("50"), "quantity": number("2"), "amount": number("120")}
    fields[operand] = (
        absent() if status == "absent" else ungrounded("120,00", value=Decimal("120.00"))
    )
    kit = only_rows(kind, fields["price"], fields["quantity"], fields["amount"])

    result = run_a01(kit)

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


@pytest.mark.parametrize(("kind", "count"), [("work", 0), ("labor", 1)])
def test_reverse_rounding_allowed_for_calc_price(kind: RowKind, count: int) -> None:
    """Обратное округление допустимо для цены калькуляции."""
    kit = only_rows(kind, number("3.33"), number("30"), number("100.00"))

    assert [item.check_id for item in run_a01(kit).findings] == [CHECK_ID] * count


@pytest.mark.parametrize("kind", KINDS)
def test_both_row_kinds_use_configured_tolerance(kind: RowKind) -> None:
    """Оба вида строк используют настроенный допуск."""
    kit = only_rows(kind, number("50"), number("2"), number("100.02"))
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID].params["line_tolerance"] = "0.02"

    assert len(run_a01(kit).findings) == 1
    assert run_a01(kit, rules).findings == []


@pytest.mark.parametrize(
    ("ordinary_price", "count"),
    [("50", 1), ("60", 0), (None, 1)],
    ids=["both-products-differ", "normal-price-matches", "hourly-only"],
)
def test_one_calculation_chosen_for_calc_row(ordinary_price: str | None, count: int) -> None:
    """Для строки калькуляции выбирается один расчёт."""
    kit = only_rows(
        "work",
        number(ordinary_price) if ordinary_price is not None else absent(),
        number("2") if ordinary_price is not None else absent(),
        number("120"),
    )
    row = kit.work_items[0].model_copy(update={"rate": number("3"), "hours": number("10")})
    kit = kit.model_copy(update={"work_items": [row]})

    findings = run_a01(kit).findings
    assert [item.check_id for item in findings] == [CHECK_ID] * count
    if findings:
        assert findings[0].compared[2].label == ("Цена" if ordinary_price is not None else "Ставка")


@pytest.mark.parametrize(
    ("rate", "hours", "amount", "count"),
    [
        ("3", "10", "30", 0),
        ("3", "10", "30.01", 0),
        ("3", "10", "30.02", 1),
        ("3.33", "30", "100.00", 1),
        ("50", "2.125", "106.25", 0),
        ("50", "0", "0.02", 1),
    ],
)
def test_hourly_calc_checks_product_with_tolerance(
    rate: str, hours: str, amount: str, count: int
) -> None:
    """Почасовая калькуляция сверяет произведение с допуском."""
    kit = only_rows("work", absent(), absent(), number(amount))
    row = kit.work_items[0].model_copy(update={"rate": number(rate), "hours": number(hours)})
    kit = kit.model_copy(update={"work_items": [row]})

    assert [item.check_id for item in run_a01(kit).findings] == [CHECK_ID] * count


@pytest.mark.parametrize(
    "update",
    [
        pytest.param({"rate": None}, id="no-rate"),
        pytest.param({"hours": absent()}, id="absent-hours"),
        pytest.param({"rate": ungrounded("3", value=Decimal("3"))}, id="ungrounded-rate"),
        pytest.param({"amount": ungrounded("120", value=Decimal("120"))}, id="ungrounded-amount"),
        pytest.param({"price": number("50")}, id="partial-unit-pair"),
        pytest.param({"qty": ungrounded("2", value=Decimal("2"))}, id="ungrounded-unit-column"),
    ],
)
def test_hourly_calc_requires_confirmed_fields_of_its_format(
    update: dict[str, object],
) -> None:
    """Почасовая калькуляция требует подтверждённых полей своего формата."""
    kit = only_rows("work", absent(), absent(), number("120"))
    row = kit.work_items[0].model_copy(update={"rate": number("3"), "hours": number("10")} | update)
    kit = kit.model_copy(update={"work_items": [row]})

    assert not run_a01(kit).findings


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("mode", ["on", "silent", "off"])
def test_calc_and_statement_rows_follow_a01_mode(
    kind: RowKind, mode: Literal["on", "silent", "off"]
) -> None:
    """Строки калькуляции и справки следуют режиму A01."""
    kit = only_rows(kind, number("50"), number("2"), number("120"))
    rules = (rules_silent() if mode == "silent" else RULES_ON).model_copy(deep=True)
    if mode == "off":
        rules.checks[CHECK_ID] = RuleConfig(mode="off")

    result = run_a01(kit, rules)

    assert [item.check_id for item in result.findings] == ([CHECK_ID] if mode == "on" else [])
    assert [item.check_id for item in result.silent] == ([CHECK_ID] if mode == "silent" else [])
    assert result.skipped == []


def cited_decimal(doc: ParsedDocument, token: str, quote: str) -> Sourced[Decimal]:
    return quoted(doc, Decimal(token.replace(",", ".")), quote)


def iter_evidence(value: object) -> Iterator[Evidence]:
    if isinstance(value, Evidence):
        yield value
    elif isinstance(value, BaseModel):
        for _, field in value:
            yield from iter_evidence(field)
    elif isinstance(value, list):
        for item in value:
            yield from iter_evidence(item)


def assert_evidence_source(kit: Kit, evidence: Evidence) -> None:
    documents = {doc.doc_id: doc for doc in kit.documents}
    assert evidence.doc_id in documents, evidence
    pages = {page.number: page for page in documents[evidence.doc_id].pages}
    assert evidence.page in pages, evidence
    lines = {line.id: line.text for line in pages[evidence.page].lines}
    assert evidence.line_ids and all(line_id in lines for line_id in evidence.line_ids), evidence
    source = "\n".join(lines[line_id] for line_id in evidence.line_ids)
    assert evidence.quote and evidence.quote in source, (evidence, source)


def documented_kit(kind: RowKind) -> Kit:
    return with_documented_rows(make_kit(), kind, ERROR_LINES)


def with_document(
    kit: Kit, document: ParsedDocument, kind: Literal["act", "calculation", "primary"]
) -> Kit:
    documents = [*kit.documents, document]
    segment = Segment(
        doc_id=document.doc_id,
        kind=kind,
        primary_kind="labor_statement" if kind == "primary" else None,
        page_from=1,
        page_to=1,
    )
    return kit.model_copy(
        update={
            "documents": documents,
            "kit_id": kit_id_for(doc.doc_id for doc in documents),
            "segments": [*kit.segments, segment],
        }
    )


def with_documented_rows(kit: Kit, kind: RowKind, lines: tuple[str, ...]) -> Kit:
    title = "Учебная калькуляция" if kind == "work" else "Учебная справка № 7 от 12.12.2026"
    document = make_parsed_doc([title, *lines], name=f"synthetic-{kind}-a01.pdf")
    kit = with_document(kit, document, "calculation" if kind == "work" else "primary")
    work_rows = []
    labor_rows = []
    for line in lines:
        item, name, quantity, price, amount = line.split()
        qty = cited_decimal(document, quantity, f"{item} {name} {quantity}")
        unit_price = cited_decimal(document, price, f"{item} {name} {quantity} {price}")
        total = cited_decimal(document, amount, line)
        if kind == "work":
            work_rows.append(
                WorkItem(
                    id=f"work_item:{document.doc_id}:{item}",
                    doc_id=document.doc_id,
                    page_from=1,
                    page_to=1,
                    evidence=found(document, line),
                    number=quoted(document, item, f"{item} {name}"),
                    name=quoted(document, name, name),
                    unit=absent(),
                    price=unit_price,
                    qty=qty,
                    amount=total,
                )
            )
        else:
            labor_rows.append(LaborRow(rate=unit_price, hours=qty, amount=total))

    if kind == "work":
        return kit.model_copy(update={"work_items": [*kit.work_items, *work_rows]})

    primary = PrimaryDoc(
        id=f"primary:{document.doc_id}:1",
        doc_id=document.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(document, title),
        kind="labor_statement",
        number=quoted(document, "7", "№ 7"),
        doc_date=quoted(document, date(2026, 12, 12), "от 12.12.2026"),
        amount=absent(),
        counterparty=absent(),
        inn=absent(),
        periods=[],
        purpose=absent(),
        payment_kind=None,
        refs=[],
    )
    statement = LaborStatement(
        id=f"labor:{document.doc_id}:1",
        doc_id=document.doc_id,
        page_from=1,
        page_to=1,
        evidence=primary.evidence,
        primary_doc_id=primary.id,
        rows=labor_rows,
        total_net=absent(),
        vat=absent(),
        total_gross=absent(),
    )
    return kit.model_copy(
        update={
            "primary_docs": [*kit.primary_docs, primary],
            "labor_statements": [*kit.labor_statements, statement],
        }
    )


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_hourly_calc_keeps_source_evidence_and_ids(mode: str) -> None:
    """Почасовая калькуляция сохраняет исходные основания и id."""
    kit = with_documented_rows(make_kit(), "work", ERROR_LINES[:1])
    base, row = kit.work_items
    row = row.model_copy(
        update={"rate": row.price, "hours": row.qty, "price": absent(), "qty": absent()}
    )
    kit = kit.model_copy(update={"work_items": [base, row]})
    rules = RULES_ON if mode == "on" else rules_silent()

    result = run_a01(kit, rules)

    [finding] = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    assert [side.label for side in finding.compared] == [
        "Стоимость строки калькуляции",
        "Расчётная стоимость",
        "Ставка",
        "Часы",
    ]
    assert row.rate is not None and row.hours is not None
    assert [side.evidence for side in finding.compared] == [
        row.amount.evidence,
        None,
        row.rate.evidence,
        row.hours.evidence,
    ]
    for side in finding.compared:
        if side.evidence is not None:
            assert_evidence_source(kit, side.evidence)
    assert [side.entity_id for side in finding.compared] == [row.id, None, row.id, row.id]


@pytest.mark.parametrize(
    ("kind", "amount_label", "price_label", "quantity_label"),
    [
        ("work", "Стоимость строки калькуляции", "Цена", "Количество"),
        ("labor", "Сумма строки бухгалтерской справки", "Ставка", "Часы"),
    ],
)
def test_separate_findings_and_source_evidence(
    kind: RowKind, amount_label: str, price_label: str, quantity_label: str
) -> None:
    """Отдельные замечания сохраняют исходные основания."""
    kit = documented_kit(kind)
    doc = kit.documents[-1]

    first, second = run_a01(kit).findings

    assert first.id != second.id
    for item, line in zip((first, second), doc.pages[0].lines[1:], strict=True):
        assert item.message.startswith(amount_label)
        assert (
            item.recommendation
            == "Сверьте стоимость строки с произведением цены и количества либо ставки и часов."
        )
        assert [side.label for side in item.compared] == [
            amount_label,
            "Расчётная стоимость",
            price_label,
            quantity_label,
        ]
        assert [side.evidence for side in item.compared] == [
            found(doc, line.text),
            None,
            found(doc, line.text.rsplit(" ", 1)[0]),
            found(doc, line.text.rsplit(" ", 2)[0]),
        ]
        if kind == "labor":
            assert all(side.entity_id is None for side in item.compared)


@pytest.mark.parametrize("kind", KINDS)
def test_row_order_and_fractional_zeros_do_not_change_fingerprints(kind: RowKind) -> None:
    """Перестановка строк и дробные нули не меняют отпечатки."""
    kit = documented_kit(kind)
    if kind == "work":
        base_row, *error_rows = kit.work_items
        rows = [
            row.model_copy(
                update={"price": row.price.model_copy(update={"value": Decimal("50.0000")})}
            )
            for row in reversed(error_rows)
        ]
        reordered = kit.model_copy(update={"work_items": [*rows, base_row]})
    else:
        base_statement, statement = kit.labor_statements
        labor_rows = [
            row.model_copy(
                update={"hours": row.hours.model_copy(update={"value": Decimal("2.00")})}
            )
            for row in reversed(statement.rows)
        ]
        reordered = kit.model_copy(
            update={
                "labor_statements": [
                    statement.model_copy(update={"rows": labor_rows}),
                    base_statement,
                ]
            }
        )

    expected = run_a01(kit)

    assert len(expected.findings) == 2
    assert run_a01(reordered) == expected


def integration_kit(act_error: bool, work_error: bool, labor_error: bool) -> Kit:
    kit = make_kit()
    if act_error:
        line = "103 Доставка шт. 2 100,00 2 50,00 120,00"
        document = make_parsed_doc(["Учебный акт", line], name="synthetic-act-a01.pdf")
        act_row = ActRow(
            id=f"act_row:{document.doc_id}:103",
            doc_id=document.doc_id,
            page_from=1,
            page_to=1,
            evidence=found(document, line),
            number=quoted(document, "103", "103 Доставка"),
            name=quoted(document, "Доставка", "Доставка"),
            unit=quoted(document, "шт.", "шт."),
            plan_qty=cited_decimal(document, "2", "шт. 2"),
            plan_amount=cited_decimal(document, "100,00", "шт. 2 100,00"),
            fact_qty=cited_decimal(document, "2", "100,00 2"),
            price=cited_decimal(document, "50,00", "2 50,00"),
            fact_amount=cited_decimal(document, "120,00", "50,00 120,00"),
        )
        kit = with_document(kit, document, "act")
        kit = kit.model_copy(update={"act_rows": [*kit.act_rows, act_row]})
    if work_error:
        kit = with_documented_rows(kit, "work", ERROR_LINES[:1])
    if labor_error:
        kit = with_documented_rows(kit, "labor", ERROR_LINES[:1])
    return kit


@pytest.mark.parametrize(
    ("act_error", "work_error", "labor_error"),
    [(True, True, True), (False, True, True), (True, False, True), (True, True, False)],
)
def test_a01_finds_errors_in_all_row_kinds_in_one_kit(
    act_error: bool, work_error: bool, labor_error: bool
) -> None:
    """A01 находит ошибки во всех видах строк в одном комплекте."""
    kit = integration_kit(act_error, work_error, labor_error)

    result = checks.run(kit, without_row_checks(RULES_ON), norms=NO_NORMS)

    arithmetic = [item for item in result.findings if item.check_id == "A01_arithmetic"]
    assert [item.compared[0].label for item in arithmetic] == [
        label
        for present, label in (
            (act_error, "Стоимость строки"),
            (work_error, "Стоимость строки калькуляции"),
            (labor_error, "Сумма строки бухгалтерской справки"),
        )
        if present
    ]
    for finding in arithmetic:
        sources = list(iter_evidence(finding))
        assert len(sources) == 3
        for source in sources:
            assert_evidence_source(kit, source)
    other = [item for item in result.findings if item.check_id != "A01_arithmetic"]
    if labor_error:
        [unmentioned] = other
        assert unmentioned.check_id == "B04_primary_refs" and unmentioned.bucket == "manual"
        assert unmentioned.compared[0].entity_id == kit.primary_docs[-1].id
        assert unmentioned.compared[0].evidence == kit.primary_docs[-1].number.evidence
    else:
        assert other == []


def test_all_kit_links_point_to_existing_entities() -> None:
    """Все связи комплекта указывают на существующие сущности."""
    kit = integration_kit(act_error=True, work_error=True, labor_error=True)
    entities = {
        item.id
        for item in [
            *kit.headers,
            *kit.work_items,
            *kit.act_rows,
            *kit.fin_rows,
            *kit.primary_docs,
            *kit.labor_statements,
            *kit.sections,
            *kit.figures,
            *(ref for row in kit.fin_rows for ref in row.doc_refs),
            *(ref for primary in kit.primary_docs for ref in primary.refs),
        ]
    }
    missing = {
        (link.kind, target)
        for link in kit.links
        for target in (link.left_id, link.right_id)
        if target is not None and target not in entities
    }
    assert missing == set()
    assert all(link in kit.links for link in make_kit().links)

    primary_docs = {primary.id: primary for primary in kit.primary_docs}
    for statement in kit.labor_statements:
        assert statement.primary_doc_id in primary_docs
        primary = primary_docs[statement.primary_doc_id]
        assert (primary.kind, primary.doc_id) == ("labor_statement", statement.doc_id)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("integrated", [False, True], ids=["documented", "integrated"])
def test_field_evidence_belongs_to_entity_document(kind: RowKind, integrated: bool) -> None:
    """Основания полей принадлежат документу сущности."""
    kit = (
        integration_kit(act_error=True, work_error=True, labor_error=True)
        if integrated
        else (documented_kit(kind))
    )
    entities = kit.work_items if kind == "work" else kit.primary_docs
    assert entities
    for entity in entities:
        for source in iter_evidence(entity):
            assert source.doc_id == entity.doc_id, (entity.id, source)
            assert entity.page_from <= source.page <= entity.page_to, (entity.id, source)
            assert_evidence_source(kit, source)
