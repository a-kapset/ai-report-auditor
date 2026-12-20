from datetime import date
from decimal import Decimal
from itertools import permutations
from typing import Literal

import pytest

from auditor.models import DocRef, Kit, KitMeta, Link, Sourced, kit_id_for
from tests.checks.test_a01_arithmetic import RULES_ON, run_a01
from tests.factories import absent, make_kit, make_parsed_doc, quoted, rules_silent, ungrounded


def finance_kit(
    *,
    merged: Literal["fact", "accepted", "both"] | None = None,
    fact_total: str | None = "200.00",
    accepted_total: str | None = "180.00",
    labor_total: str | None = None,
    row_count: int = 2,
) -> Kit:
    fact_merged = merged in ("fact", "both")
    accepted_merged = merged in ("accepted", "both")
    fin = make_parsed_doc(
        [
            *(
                f"Позиция {index} 100,00 факт 90,00 зачёт, справка № 7 от 12.12.2026"
                for index in range(1, row_count + 1)
            ),
            "Группа: 100,00 факт 90,00 зачёт",
            f"Итого факта {fact_total}",
            f"Итого к зачёту {accepted_total}",
        ],
        name="synthetic-finance.pdf",
    )
    labor = make_parsed_doc(
        ["Справка № 7 от 12.12.2026", f"Итого с НДС {labor_total}"],
        name="synthetic-statement.pdf",
    )
    base = make_kit()
    fin_header = next(item for item in base.headers if item.kind == "fin_report")

    def fin_sum(value: str | None, label: str) -> Sourced[Decimal]:
        return absent() if value is None else quoted(fin, Decimal(value), f"{label} {value}")

    header = fin_header.model_copy(
        update={
            "id": f"header:{fin.doc_id}:fin_report",
            "doc_id": fin.doc_id,
            "page_to": 1,
            "period": absent(),
            "fact_total": fin_sum(fact_total, "Итого факта"),
            "total": fin_sum(accepted_total, "Итого к зачёту"),
        }
    )
    primary_label = "Справка № 7 от 12.12.2026"
    primary = next(item for item in base.primary_docs if item.kind == "labor_statement")
    primary = primary.model_copy(
        update={
            "id": f"primary:{labor.doc_id}:1",
            "doc_id": labor.doc_id,
            "page_from": 1,
            "page_to": 1,
            "evidence": quoted(labor, "7", primary_label).evidence,
            "number": quoted(labor, "7", "Справка № 7"),
            "doc_date": quoted(labor, date(2026, 12, 12), "12.12.2026"),
            "amount": absent(),
        }
    )
    statement = base.labor_statements[0].model_copy(
        update={
            "id": f"labor:{labor.doc_id}:1",
            "doc_id": labor.doc_id,
            "page_from": 1,
            "page_to": 1,
            "evidence": primary.evidence,
            "primary_doc_id": primary.id,
            "rows": [],
            "total_net": absent(),
            "vat": absent(),
            "total_gross": (
                quoted(labor, Decimal(labor_total), f"Итого с НДС {labor_total}")
                if labor_total is not None
                else absent()
            ),
        }
    )
    rows = []
    links = []
    for index in range(1, row_count + 1):
        prefix = f"Позиция {index}"
        ref_label = f"{prefix} 100,00 факт 90,00 зачёт, справка № 7 от 12.12.2026"
        ref = DocRef(
            id=f"docref:{fin.doc_id}:{index}",
            kind="labor_statement",
            number=quoted(fin, "7", ref_label),
            doc_date=quoted(fin, date(2026, 12, 12), ref_label),
        )
        rows.append(
            base.fin_rows[0].model_copy(
                update={
                    "id": f"fin_row:{fin.doc_id}:{index}",
                    "doc_id": fin.doc_id,
                    "evidence": quoted(fin, str(index), prefix).evidence,
                    "number": quoted(fin, str(index), prefix),
                    "name": absent(),
                    "unit": absent(),
                    "qty_plan": absent(),
                    "qty_fact": absent(),
                    "plan_amount": absent(),
                    "fact_amount": quoted(
                        fin,
                        Decimal("100.00"),
                        "Группа: 100,00 факт" if fact_merged else f"{prefix} 100,00 факт",
                    ),
                    "accepted_amount": quoted(
                        fin,
                        Decimal("90.00"),
                        "Группа: 100,00 факт 90,00 зачёт"
                        if accepted_merged
                        else f"{prefix} 100,00 факт 90,00 зачёт",
                    ),
                    "amount_group": "group-1" if merged else None,
                    "pages": [],
                    "pages_raw": absent(),
                    "doc_refs": [ref] if labor_total is not None else [],
                }
            )
        )
        links.append(
            Link(
                kind="docref_primary",
                left_id=ref.id,
                right_id=primary.id,
                method="number",
                score=0.9,
            )
        )

    return Kit(
        kit_id=kit_id_for([fin.doc_id, labor.doc_id]),
        documents=[fin, labor],
        segments=[],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        headers=[header],
        work_items=[],
        act_rows=[],
        fin_rows=rows,
        primary_docs=[primary],
        labor_statements=[statement],
        sections=[],
        figures=[],
        links=links if labor_total is not None else [],
    )


@pytest.mark.parametrize(
    ("merged", "fact", "accepted"),
    [
        (None, "200,00", "180,00"),
        ("fact", "100,00", "180,00"),
        ("accepted", "200,00", "90,00"),
        ("both", "100,00", "90,00"),
    ],
)
@pytest.mark.parametrize("mode", ["on", "silent"])
def test_amount_in_merged_column_counted_once(
    merged: Literal["fact", "accepted", "both"] | None,
    fact: str,
    accepted: str,
    mode: str,
) -> None:
    """Сумма в объединённой колонке учитывается один раз."""
    kit = finance_kit(merged=merged, fact_total="1", accepted_total="2")
    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    items, inactive = (
        (result.findings, result.silent) if mode == "on" else (result.silent, result.findings)
    )
    assert not inactive and not result.skipped
    assert [item.compared[1].value for item in items] == [fact, accepted]
    for item, head_field, column in zip(
        items,
        (kit.headers[0].fact_total, kit.headers[0].total),
        ("fact_amount", "accepted_amount"),
        strict=True,
    ):
        assert item.compared[0].entity_id == kit.headers[0].id
        assert item.compared[0].evidence == head_field.evidence
        assert {side.entity_id for side in item.compared[2:]} == {row.id for row in kit.fin_rows}
        assert [side.evidence for side in item.compared[2:]] == [
            getattr(row, column).evidence for row in kit.fin_rows
        ]
    assert run_a01(kit.model_copy(update={"fin_rows": kit.fin_rows[::-1]}), rules) == result


def test_old_form_checks_fact_and_leaves_absent_offset() -> None:
    """Старая форма проверяет факт и оставляет отсутствующий зачёт."""
    kit = finance_kit(fact_total="199.98", accepted_total=None)
    for row in kit.fin_rows:
        row.accepted_amount = absent()
    [item] = run_a01(kit).findings
    assert [side.value for side in item.compared[:2]] == ["199,98", "200,00"]


@pytest.mark.parametrize("column", ["fact", "accepted"])
def test_different_quote_bounds_do_not_duplicate_shared_cell(
    column: Literal["fact", "accepted"],
) -> None:
    """Разные границы цитат не дублируют общую ячейку."""
    is_fact = column == "fact"
    kit = finance_kit(
        merged=column, fact_total="1" if is_fact else None, accepted_total=None if is_fact else "1"
    )
    row = kit.fin_rows[1]
    field_name = "fact_amount" if is_fact else "accepted_amount"
    shorter = quoted(
        kit.documents[0],
        Decimal(100 if is_fact else 90),
        "Группа: 100,00" if is_fact else "Группа: 100,00 факт 90,00",
    )
    setattr(row, field_name, shorter)

    [item] = run_a01(kit).findings

    assert item.compared[1].value == ("100,00" if is_fact else "90,00")
    assert [side.evidence for side in item.compared[2:]] == [
        getattr(kit.fin_rows[0], field_name).evidence,
        shorter.evidence,
    ]


def group_fragment(kit: Kit, value: int, fragment: str) -> Sourced[Decimal]:
    # Короткие цитаты встречаются и в других строках. Фиксируем строку группы.
    cell = quoted(kit.documents[0], Decimal(value), "Группа: 100,00 факт 90,00 зачёт")
    assert cell.evidence is not None and fragment in cell.evidence.quote
    cell.raw = fragment
    cell.evidence.quote = fragment
    return cell


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("multiplier", [1, 2])
def test_three_reads_of_shared_cell_with_full_quote(mode: str, multiplier: int) -> None:
    """Проверяет три чтения общей ячейки с полной цитатой."""
    kit = finance_kit(
        merged="both",
        fact_total=str(100 * multiplier),
        accepted_total=str(90 * multiplier),
        labor_total=str(100 * multiplier),
        row_count=3,
    )
    rules = RULES_ON if mode == "on" else rules_silent()
    fragments = (
        ("Группа: 100,00", "факт 90,00"),
        ("Группа: 100,00 факт", "факт 90,00 зачёт"),
        ("100,00 факт", "90,00 зачёт"),
    )
    for order in permutations(fragments):
        for row, (fact, accepted) in zip(kit.fin_rows, order, strict=True):
            row.fact_amount = group_fragment(kit, 100, fact)
            row.accepted_amount = group_fragment(kit, 90, accepted)
        result = run_a01(kit, rules)
        items = result.findings if mode == "on" else result.silent
        assert not (result.silent if mode == "on" else result.findings)
        expected = [] if multiplier == 1 else ["100,00", "90,00", "100,00"]
        assert [item.compared[1].value for item in items] == expected
        for index, item in enumerate(items):
            amounts = [
                row.accepted_amount if index == 1 else row.fact_amount for row in kit.fin_rows
            ]
            assert [(side.entity_id, side.evidence) for side in item.compared[2:5]] == [
                (row.id, amount.evidence) for row, amount in zip(kit.fin_rows, amounts, strict=True)
            ]


def test_ambiguous_short_quote_does_not_merge_different_cells() -> None:
    """Неоднозначная короткая цитата не склеивает разные ячейки."""
    kit = finance_kit(merged="fact", fact_total="1", accepted_total="2", row_count=3)
    fragments = ("Группа: 100,00", "100,00", "100,00 факт")
    for row, fragment in zip(kit.fin_rows, fragments, strict=True):
        row.fact_amount = group_fragment(kit, 100, fragment)

    [item] = run_a01(kit).findings

    assert item.compared[1].label == "Сумма к зачёту"
    assert item.compared[1].value == "270,00"


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("accepted", ["99", "98"])
def test_matching_fingerprints_do_not_lose_second_column_check(mode: str, accepted: str) -> None:
    """Совпадение отпечатков не теряет сверку второй колонки."""
    kit = finance_kit()
    doc = make_parsed_doc(
        ["1 | Факт 100,00 | Зачёт 100,00", f"Итого факт 99,00 | зачёт {accepted},00"]
    )
    kit.documents = [doc]
    kit.kit_id = kit_id_for([doc.doc_id])
    kit.primary_docs = []
    kit.labor_statements = []
    header = kit.headers[0]
    header.doc_id = doc.doc_id
    header.id = f"header:{doc.doc_id}:fin_report"
    header.fact_total = quoted(doc, Decimal(99), "факт 99,00")
    header.total = quoted(doc, Decimal(accepted), f"зачёт {accepted},00")
    row = kit.fin_rows[0]
    kit.fin_rows = [row]
    row.doc_id = doc.doc_id
    row.id = f"fin_row:{doc.doc_id}:1"
    row.number = quoted(doc, "1", "1 |")
    row.evidence = row.number.evidence
    row.fact_amount = quoted(doc, Decimal(100), "Факт 100,00")
    row.accepted_amount = quoted(doc, Decimal(100), "Зачёт 100,00")
    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    items = result.findings if mode == "on" else result.silent
    assert len(items) == (1 if accepted == "99" else 2)
    assert not (result.silent if mode == "on" else result.findings)
    compared = [side for item in items for side in item.compared]
    assert [(side.label, side.value) for side in compared if side.entity_id is None] == [
        ("Сумма фактических затрат", "100,00"),
        ("Сумма к зачёту", "100,00"),
    ]
    assert [(side.entity_id, side.evidence) for side in compared if side.evidence] == [
        (header.id, header.fact_total.evidence),
        (row.id, row.fact_amount.evidence),
        (header.id, header.total.evidence),
        (row.id, row.accepted_amount.evidence),
    ]


def test_number_link_without_confirmed_detail_gives_no_money_check() -> None:
    """Связь number без подтверждённого реквизита не даёт денежной сверки."""
    kit = finance_kit(fact_total=None, accepted_total=None, labor_total="1")
    ref = kit.fin_rows[0].doc_refs[0]
    ref.number = ungrounded("7", "7")
    ref.doc_date = absent()

    assert not run_a01(kit).findings


@pytest.mark.parametrize("variant", ["different-quotes", "vlm-no-lines"])
def test_single_bbox_is_not_enough_to_merge_amounts(variant: str) -> None:
    """Одной рамки недостаточно для объединения сумм."""
    kit = finance_kit(merged="fact", fact_total="1", accepted_total=None)
    row = kit.fin_rows[1]
    if variant == "different-quotes":
        evidence = row.fact_amount.evidence
        assert evidence is not None
        row.fact_amount = row.fact_amount.model_copy(
            update={
                "evidence": evidence.model_copy(update={"quote": "100,00 факт 90,00"}),
            }
        )
    else:
        row.fact_amount = quoted(kit.documents[0], Decimal(100), "Группа: 100,00")
        for item in kit.fin_rows:
            evidence = item.fact_amount.evidence
            assert evidence is not None
            item.fact_amount = item.fact_amount.model_copy(
                update={"evidence": evidence.model_copy(update={"channel": "vlm", "line_ids": []})}
            )
    [item] = run_a01(kit).findings
    assert item.compared[1].value == "200,00"


@pytest.mark.parametrize("problem", ["missing", "ungrounded", "currency", "conflicting-cell"])
def test_incomplete_or_unmatchable_fact_is_not_summed(problem: str) -> None:
    """Неполный или несопоставимый факт не складывается."""
    kit = finance_kit(merged="fact", fact_total="1", accepted_total="2")
    row = kit.fin_rows[0]
    if problem == "missing":
        row.fact_amount = absent()
    elif problem == "ungrounded":
        row.fact_amount = ungrounded("100,00", Decimal("100"))
    elif problem == "currency":
        row.currency = "CNY"
    else:
        row.fact_amount = row.fact_amount.model_copy(update={"value": Decimal("120")})

    assert [item.compared[1].value for item in run_a01(kit).findings] == (
        [] if problem == "currency" else ["180,00"]
    )


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("merged,expected", [(None, "200,00"), ("fact", "100,00")])
def test_statement_check_uses_reference_fact_and_confirmed_total(
    mode: str,
    merged: Literal["fact"] | None,
    expected: str,
) -> None:
    """Сверка справки использует факт ссылки и подтверждённый итог."""
    kit = finance_kit(merged=merged, fact_total=None, accepted_total=None, labor_total="1")
    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    [item] = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    statement = kit.labor_statements[0]
    assert item.compared[0].evidence == statement.total_gross.evidence
    assert item.compared[0].entity_id == statement.id
    assert item.compared[1].value == expected and item.compared[1].entity_id is None
    assert item.confidence == pytest.approx(0.9)
    assert {side.entity_id for side in item.compared[2:]} >= {
        *(row.id for row in kit.fin_rows),
        *(row.doc_refs[0].id for row in kit.fin_rows),
    }
    assert (
        run_a01(
            kit.model_copy(update={"fin_rows": kit.fin_rows[::-1], "links": kit.links[::-1]}), rules
        )
        == result
    )


@pytest.mark.parametrize(
    "problem",
    [
        "partial",
        "unresolved",
        "ambiguous",
        "two-statements",
        "missing-amount",
        "foreign-row",
        "foreign-primary",
        "missing-statement",
    ],
)
def test_statement_is_not_checked_on_incomplete_or_ambiguous_chain(problem: str) -> None:
    """Справка не сверяется по неполной или неоднозначной цепочке."""
    kit = finance_kit(fact_total=None, accepted_total=None, labor_total="1")
    if problem == "partial":
        kit.links[1].method = "partial"
    elif problem == "unresolved":
        kit.links[1].right_id = None
    elif problem in ("ambiguous", "two-statements"):
        primary = kit.primary_docs[0].model_copy(update={"id": "second-primary"})
        kit.primary_docs.append(primary)
        kit.labor_statements.append(
            kit.labor_statements[0].model_copy(
                update={"id": "second-statement", "primary_doc_id": primary.id}
            )
        )
        if problem == "two-statements":
            ref = kit.fin_rows[1].doc_refs[0].model_copy(update={"id": "second-ref"})
            kit.fin_rows[1].doc_refs.append(ref)
            kit.links.append(
                kit.links[1].model_copy(update={"left_id": ref.id, "right_id": primary.id})
            )
        else:
            kit.links.append(kit.links[1].model_copy(update={"right_id": primary.id}))
    elif problem == "missing-amount":
        kit.fin_rows[1].fact_amount = ungrounded("100", Decimal("100"))
    elif problem == "foreign-row":
        kit.fin_rows[1].currency = "CNY"
    elif problem == "foreign-primary":
        kit.primary_docs[0].currency = "CNY"
    else:
        kit.labor_statements = []
    assert not run_a01(kit).findings


def test_shared_cell_with_unlinked_row_cannot_fully_go_to_statement() -> None:
    """Общую ячейку с непривязанной строкой нельзя целиком отнести к справке."""
    kit = finance_kit(merged="fact", fact_total=None, accepted_total=None, labor_total="1")
    kit.fin_rows[1].doc_refs = []
    kit.links.pop()
    kit.fin_rows[1].fact_amount = quoted(kit.documents[0], Decimal(100), "Группа: 100,00")
    assert not run_a01(kit).findings


def test_vlm_without_lines_in_reference_moves_finding_to_manual() -> None:
    """VLM без строк в ссылке переводит замечание в ручную проверку."""
    kit = finance_kit(fact_total=None, accepted_total=None, labor_total="1")
    ref = kit.fin_rows[0].doc_refs[0]
    evidence = ref.number.evidence
    assert evidence is not None
    ref.number = ref.number.model_copy(
        update={"evidence": evidence.model_copy(update={"channel": "vlm", "line_ids": []})}
    )
    [item] = run_a01(kit).findings
    assert item.bucket == "manual"
    assert any(
        side.evidence == ref.number.evidence and side.entity_id == ref.id for side in item.compared
    )


def test_zero_discrepancy_and_tolerance_boundary_for_statement() -> None:
    """Проверяет нулевое расхождение и границу допуска для справки."""
    for total in ("200.00", "200.01"):
        assert not run_a01(finance_kit(labor_total=total)).findings
    [item] = run_a01(finance_kit(labor_total="200.02")).findings
    assert item.compared[1].value == "200,00"
