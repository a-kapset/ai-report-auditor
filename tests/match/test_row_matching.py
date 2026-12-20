from decimal import Decimal
from itertools import permutations
from typing import Any, Literal

import pytest

from auditor import match
from auditor.models import (
    ActRow,
    FinTableRow,
    Kit,
    KitMeta,
    Link,
    ParsedDocument,
    Segment,
    WorkItem,
    kit_id_for,
)
from tests.factories import absent, found, make_kit, make_parsed_doc, quoted, ungrounded

type RowKind = Literal["act", "upd", "fin_table"]
type Description = tuple[str | None, str | None]


def position(
    file_name: str, entity: str, description: Description, *, extra_lines: tuple[str, ...] = ()
) -> tuple[ParsedDocument, dict[str, Any]]:
    number, name = description
    title = "Учебная позиция"
    lines = [title, *(text for text in (number, name) if text is not None), *extra_lines]
    doc = make_parsed_doc(lines, name=f"{file_name}.pdf", extra_pages=[lines])
    fields = {
        "id": f"{entity}:{doc.doc_id}:1",
        "doc_id": doc.doc_id,
        "page_from": 1,
        "page_to": 1,
        "evidence": found(doc, title),
        "number": quoted(doc, number, number) if number is not None else absent(),
        "name": quoted(doc, name, name) if name is not None else absent(),
        "unit": absent(),
    }
    return doc, fields


def rows_kit(row: Description, *items: Description, kind: RowKind = "act") -> Kit:
    candidates = []
    documents = []
    for index, item in enumerate(items, start=1):
        doc, fields = position(f"calculation-{index}", "work_item", item)
        documents.append(doc)
        candidates.append(WorkItem(**fields, qty=absent(), price=absent(), amount=absent()))

    act_rows = []
    fin_rows = []
    if kind == "fin_table":
        doc, fields = position(kind, "fin_row", row)
        fin_rows.append(
            FinTableRow(
                **fields,
                qty_plan=absent(),
                qty_fact=absent(),
                plan_amount=absent(),
                fact_amount=absent(),
                accepted_amount=absent(),
                doc_refs=[],
                pages=[],
                pages_raw=absent(),
            )
        )
    else:
        doc, fields = position(kind, "act_row", row)
        act_rows.append(
            ActRow(
                **fields,
                plan_qty=absent(),
                plan_amount=absent(),
                fact_qty=absent(),
                price=absent(),
                fact_amount=absent(),
            )
        )

    documents.append(doc)
    return Kit(
        kit_id=kit_id_for(document.doc_id for document in documents),
        documents=documents,
        segments=[Segment(doc_id=doc.doc_id, kind=kind, page_from=1, page_to=1, primary_kind=None)],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        headers=[],
        work_items=candidates,
        act_rows=act_rows,
        fin_rows=fin_rows,
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


@pytest.mark.parametrize("kind", ["act", "upd", "fin_table"])
@pytest.mark.parametrize("number", ["№ А007", None], ids=["по-номеру", "по-леммам"])
def test_calculation_item_is_left_and_report_row_is_right(kind: RowKind, number: str | None):
    """Связь направлена от позиции калькуляции к строке отчётного документа."""
    kit = rows_kit(
        (number, "сборку стоек"),
        ("A007" if number is not None else None, "стойка сборка"),
        kind=kind,
    )
    [result] = match.link(kit)
    [row] = kit.act_rows or kit.fin_rows

    assert result.kind == ("calc_fin" if kind == "fin_table" else "calc_act")
    assert result.method == ("number" if number is not None else "lexical")
    assert result.left_id == kit.work_items[0].id
    assert result.right_id == row.id
    assert result.score == 1.0


def test_quantity_unit_price_and_amount_do_not_affect_link():
    """Сопоставление по леммам сохраняется при расхождении количества, единицы, цены и суммы."""
    kit = rows_kit((None, "сборка"), (None, "сборка"))
    calc, calc_fields = position(
        "calculation", "work_item", (None, "сборка"), extra_lines=("2 шт. 10,00 20,00",)
    )
    act, act_fields = position(
        "act", "act_row", (None, "сборка"), extra_lines=("3 упаковки 15,00 45,00",)
    )
    work = kit.work_items[0].model_copy(
        update=calc_fields
        | {
            "unit": quoted(calc, "шт.", "шт."),
            "qty": quoted(calc, Decimal("2"), "2 шт."),
            "price": quoted(calc, Decimal("10.00"), "10,00"),
            "amount": quoted(calc, Decimal("20.00"), "20,00"),
        }
    )
    row = kit.act_rows[0].model_copy(
        update=act_fields
        | {
            "unit": quoted(act, "упаковка", "упаковки"),
            "fact_qty": quoted(act, Decimal("3"), "3 упаковки"),
            "price": quoted(act, Decimal("15.00"), "15,00"),
            "fact_amount": quoted(act, Decimal("45.00"), "45,00"),
        }
    )
    kit.documents = [calc, act]
    kit.kit_id = kit_id_for([calc.doc_id, act.doc_id])
    kit.segments[0].doc_id = act.doc_id
    kit.work_items = [work]
    kit.act_rows = [row]

    [result] = match.link(kit)
    assert (result.left_id, result.right_id, result.method) == (work.id, row.id, "lexical")


@pytest.mark.parametrize("number", ["7", None], ids=["точный-номер", "без-номеров"])
@pytest.mark.parametrize(
    ("left_name", "right_name"),
    [
        (
            "оформление информационных материалов шаблона S",
            "оформление информационных материалов шаблона M",
        ),
        (
            "оформление информационных материалов шаблона S12",
            "оформление информационных материалов шаблона M12",
        ),
        (
            "оформление информационных материалов шаблона 12S",
            "оформление информационных материалов шаблона 12M",
        ),
        ("оформление информационных материалов 12", "оформление информационных материалов 21"),
        ("оформление информационных материалов 1.2", "оформление информационных материалов 1.3"),
        ("оформление информационных материалов M", "оформление информационных материалов"),
    ],
    ids=[
        "буква-код",
        "код-перед-числом",
        "код-после-числа",
        "число",
        "составной-номер",
        "нет-кода",
    ],
)
def test_conflicting_hard_tokens_exclude_candidate(
    number: str | None, left_name: str, right_name: str
):
    """Различие жёстких токенов исключает кандидата до сравнения."""
    assert match.link(rows_kit((number, right_name), (number, left_name))) == []


@pytest.mark.parametrize(
    ("left", "right"), [("007", "7"), ("1.2", "1.3"), (None, "7"), ("7", None)]
)
def test_different_or_one_sided_numbers_prevent_link(left: str | None, right: str | None):
    """Для связи номера должны совпадать либо отсутствовать с обеих сторон."""
    assert match.link(rows_kit((right, "сборка"), (left, "сборка"))) == []


def test_unique_exact_number_matches_despite_name_difference():
    """Единственный точный номер даёт связь при расхождении названий."""
    kit = rows_kit(("1", "доставка"), ("1", "монтаж"), ("2", "доставка"))
    [result] = match.link(kit)
    assert (result.left_id, result.method) == (kit.work_items[0].id, "number")


def test_lexical_match_resolves_duplicate_numbers_in_any_order():
    """Леммы выделяют одну позицию среди одинаковых номеров при любой перестановке."""
    kit = rows_kit(("7", "доставка деталей"), ("7", "монтаж стоек"), ("7", "деталь доставка"))
    candidate = kit.work_items[1].id
    for order in permutations(kit.work_items):
        [result] = match.link(kit.model_copy(update={"work_items": list(order)}))
        assert (result.left_id, result.method, result.score) == (candidate, "lexical", 1.0)


@pytest.mark.parametrize("number", ["7", None], ids=["с-номером", "без-номера"])
def test_equal_lexical_scores_give_no_link(number: str | None):
    """Кандидаты с одинаковым сходством оставляют строку без пары."""
    kit = rows_kit(
        (number, "доставку деталей"), (number, "деталь доставка"), (number, "доставка деталь")
    )
    for order in permutations(kit.work_items):
        assert match.link(kit.model_copy(update={"work_items": list(order)})) == []


@pytest.mark.parametrize("kind", ["act", "upd", "fin_table"])
@pytest.mark.parametrize("number", ["7", None], ids=["общий-номер", "без-номеров"])
def test_two_candidates_above_threshold_give_no_link(kind: RowKind, number: str | None):
    """Два кандидата, прошедших порог с разными оценками, оставляют строку без пары."""
    name = "организация рекламной кампании"
    kit = rows_kit((number, name), (number, name + " в РФ"), (number, name + " в КНР"), kind=kind)
    # Без номера каждый кандидат по отдельности проходит лексический порог.
    if number is None:
        scores = []
        for item in kit.work_items:
            [link] = match.link(kit.model_copy(update={"work_items": [item]}))
            assert link.method == "lexical"
            scores.append(link.score)
        assert scores[0] > scores[1] >= 0.9

    for order in permutations(kit.work_items):
        assert match.link(kit.model_copy(update={"work_items": list(order)})) == []


@pytest.mark.parametrize("kind", ["act", "upd", "fin_table"])
@pytest.mark.parametrize("number", ["7", None], ids=["точный-номер", "без-номеров"])
def test_all_letters_in_compound_code_are_significant(kind: RowKind, number: str | None):
    """Изменение любой буквы составного кода исключает связь."""
    name = "оформление шаблона S12A"
    for different in ("оформление шаблона M12A", "оформление шаблона S12B"):
        assert match.link(rows_kit((number, name), (number, different), kind=kind)) == []

    [link] = match.link(rows_kit((number, name), (number, "S12A оформление шаблона"), kind=kind))
    assert link.method == ("number" if number is not None else "lexical")


@pytest.mark.parametrize("number", ["7", None], ids=["точный-номер", "без-номеров"])
def test_compound_codes_can_reorder_but_cannot_swap_numbers(number: str | None):
    """Перестановка целых кодов допустима. Номер остаётся частью своего кода."""
    source = (number, "шаблоны S-12 и M-15")
    other = (number, "шаблоны S-15 и M-12")
    same = (number, "шаблоны M-15 и S-12")
    assert match.link(rows_kit(source, other)) == []
    [link] = match.link(rows_kit(source, same))
    assert link.method == ("number" if number is not None else "lexical")


def test_second_candidate_at_threshold_makes_match_ambiguous():
    # В двух вариантах совпадают 19 и 18 символов из 20.
    """Второй кандидат на границе порога делает выбор неоднозначным."""
    source = (None, "abcdefghijklmnopqrst")
    above = (None, "abcdefghijklmnopqrsx")
    boundary = (None, "abcdefghijklmnopqrxy")
    assert match.link(rows_kit(source, above, boundary)) == []


@pytest.mark.parametrize("extended", ["доставка и монтаж", "доставка доставка"])
def test_additional_or_repeated_words_prevent_full_match(extended: str):
    """Дополнительные и повторяющиеся слова учитываются при сравнении названий."""
    assert match.link(rows_kit((None, "доставка"), (None, extended))) == []


@pytest.mark.parametrize(
    ("candidate", "score"),
    [
        ("abcdefghijklmnopqrsx", 0.95),
        ("abcdefghijklmnopqrxy", 0.90),
        ("abcdefghijklmnopqxyz", None),
    ],
    ids=["выше", "на-границе", "ниже"],
)
def test_lexical_threshold_of_ninety_is_inclusive(candidate: str, score: float | None):
    # В строках по 20 знаков, равны первые 19, 18 или 17 знаков.
    """Лексическое сходство ровно 90 проходит порог."""
    result = match.link(rows_kit((None, "abcdefghijklmnopqrst"), (None, candidate)))
    if score is None:
        assert result == []
    else:
        [found_link] = result
        assert found_link.method == "lexical"
        assert found_link.score == pytest.approx(score)


@pytest.mark.parametrize("side", ["work", "report"])
@pytest.mark.parametrize("source", ["ungrounded", "other-document", "other-page"])
@pytest.mark.parametrize("field", ["name", "number"])
def test_field_without_its_own_evidence_cannot_trigger_match(side: str, source: str, field: str):
    """Номер или название без собственного основания не запускает сопоставление."""
    number = "7" if field == "number" else None
    kit = rows_kit((number, "сборка"), (number, "сборка"))
    work, report = kit.work_items[0], kit.act_rows[0]
    owner, other = (work, report) if side == "work" else (report, work)
    value = "7" if field == "number" else "сборка"
    if source == "ungrounded":
        observed = ungrounded(value, value)
    elif source == "other-document":
        observed = other.number if field == "number" else other.name
    else:
        doc = next(doc for doc in kit.documents if doc.doc_id == owner.doc_id)
        observed = quoted(doc, value, value, page=2)

    if field == "number":
        owner.number = observed
    else:
        owner.name = observed
    assert match.link(kit) == []


def test_public_match_returns_row_and_primary_links_for_same_kit():
    """В одном комплекте подтверждаются связи строк, раздела и первички."""
    kit = make_kit()
    expected = [
        link.model_copy(update={"score": 1.0}) if link.kind == "section_workitem" else link
        for link in kit.links
    ]
    kit.links = []
    baseline = kit.model_dump()

    assert sorted(match.link(kit), key=link_key) == sorted(expected, key=link_key)
    assert kit.model_dump() == baseline


def link_key(link: Link) -> tuple[str, str]:
    return link.kind, link.left_id


@pytest.mark.parametrize("number", ["1", "3.4", "07.01.2"])
@pytest.mark.parametrize("dot_on_work", [False, True])
def test_act_point_ignores_one_terminal_dot(number: str, dot_on_work: bool) -> None:
    """В акте одну точку оформления пункта пропускаем только при сравнении."""
    work = number + ("." if dot_on_work else "")
    act = number + ("" if dot_on_work else ".")
    kit = rows_kit((act, "Монтаж"), (work, "Монтаж"), ("77", "Монтаж"))
    snapshot = kit.model_dump()
    [link] = match.link(kit)
    assert (link.kind, link.left_id, link.right_id, link.method) == (
        "calc_act",
        kit.work_items[0].id,
        kit.act_rows[0].id,
        "number",
    )
    assert kit.model_dump() == snapshot


@pytest.mark.parametrize(
    ("work", "act"),
    [("07", "7."), ("7.01", "7.1."), ("7/1", "7/1."), ("A1", "A1."), ("1", "1..")],
)
def test_act_point_keeps_significant_characters(work: str, act: str) -> None:
    """Ведущие нули, коды, другие разделители и повторные точки значимы."""
    assert match.link(rows_kit((act, "Печать"), (work, "Печать"))) == []


@pytest.mark.parametrize("kind", ["upd", "fin_table"])
def test_act_point_rule_is_local_to_act_segments(kind: RowKind) -> None:
    """Правило акта не меняет номер УПД или ФО с неизвестной шапкой."""
    assert match.link(rows_kit(("2.", "Печать"), ("2", "Печать"), kind=kind)) == []


def test_act_point_collision_remains_ambiguous_in_both_orders() -> None:
    """Варианты одного пункта с одинаковым названием неразличимы."""
    kit = rows_kit(("2.", "Печать"), ("2", "Печать"), ("2.", "Печать"))
    assert match.link(kit) == []
    kit.work_items.reverse()
    assert match.link(kit) == []


def test_act_point_keeps_name_token_filter() -> None:
    """Одна точка в номере не отменяет проверку буквенных кодов названия."""
    assert match.link(rows_kit(("2.", "Печать S"), ("2", "Печать M"))) == []
