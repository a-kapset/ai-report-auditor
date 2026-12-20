from decimal import Decimal

import pytest
import yaml

from auditor.models import Sourced
from eval.extraction import (
    entity_key,
    evaluate_extraction,
    load_extraction_gold,
    ungrounded_counts,
    ungrounded_share,
)
from tests.factories import make_kit


def header_gold(**fields):
    values = {
        "kind": "act",
        "number": "5",
        "doc_date": "2026-10-30",
        "contract_number": "ФИКС-1/2026",
        "contract_date": "2026-09-01",
        "period": None,
        "fact_period": {"start": "2026-10-01", "end": "2026-10-31"},
        "plan_total": "3000.00",
        "fact_total": None,
        "subtotal": None,
        "deduction": None,
        "vat_rate": None,
        "vat": None,
        "total": "3000.00",
        "currency": "RUB",
    }
    return values | fields


def act_row_gold(**fields):
    values = {
        "number": "1.",
        "name": "Подготовка учебных материалов",
        "unit": "шт.",
        "plan_qty": "2",
        "plan_amount": "3000.00",
        "fact_qty": "2",
        "price": "1500.00",
        "fact_amount": "3000.00",
        "fact_amount_net": None,
    }
    return values | fields


# --- Совпадение полей ---


def test_all_fields_of_matched_header_counted():
    """Все поля совпавшей шапки засчитываются."""
    result = evaluate_extraction({"DocHeader": [header_gold()]}, make_kit())

    assert (result.matched, result.total) == (15, 15)
    assert result.share == 1.0


def test_value_discrepancy_counts_as_field_miss():
    """Расхождение значения считается промахом поля."""
    gold = {
        "DocHeader": [
            header_gold(
                kind="invoice",
                number="9",
                doc_date="2026-10-31",
                fact_period=None,
                plan_total=None,
                total="3000.00",
            )
        ]
    }

    result = evaluate_extraction(gold, make_kit(invoice_total=Decimal("3500.00")))

    assert result.total == 15
    assert result.matched == 14
    assert [(m.entity, m.field) for m in result.mismatches] == [("DocHeader:invoice", "total")]


def test_empty_gold_field_matches_absent():
    """Пустое поле эталона совпадает с absent."""
    result = evaluate_extraction({"DocHeader": [header_gold()]}, make_kit())

    assert not any(m.field == "fact_total" for m in result.mismatches)


def test_row_number_compared_after_normalization():
    """Номер строки сравнивается после нормализации."""
    result = evaluate_extraction({"ActRow": [act_row_gold()]}, make_kit())

    assert result.matched == result.total == 9


def test_missing_entity_gives_miss_of_all_fields():
    """Ненайденная сущность даёт промах всех полей."""
    result = evaluate_extraction({"ActRow": [act_row_gold(number="7")]}, make_kit())

    assert result.matched == 0
    assert result.total == 9
    assert result.missing == ["ActRow:7"]


def test_breakdown_by_entity_kinds():
    """Разбивка по видам сущностей."""
    gold = {"DocHeader": [header_gold()], "ActRow": [act_row_gold(), act_row_gold(number="7")]}

    result = evaluate_extraction(gold, make_kit())

    assert result.by_type == {"ActRow": (9, 18), "DocHeader": (15, 15)}


def test_primary_found_by_kind_and_number():
    """Первичка ищется по виду и номеру."""
    gold = {
        "PrimaryDoc": [
            {
                "kind": "payment_order",
                "number": "41",
                "doc_date": "2026-10-20",
                "amount": "3000.00",
                "currency": "RUB",
                "pages": [2],
            },
        ]
    }

    result = evaluate_extraction(gold, make_kit())

    assert result.matched == result.total == 6


def test_primary_without_number_found_by_kind_and_date():
    """Первичка без номера ищется по виду и дате."""
    kit = make_kit()
    payment = kit.primary_docs[0]
    kit.primary_docs[0] = payment.model_copy(
        update={"number": Sourced(value=None, raw=None, evidence=None, status="absent")}
    )
    gold = {
        "PrimaryDoc": [
            {"kind": "payment_order", "number": None, "doc_date": "2026-10-20", "amount": "3000.00"}
        ]
    }

    result = evaluate_extraction(gold, kit)

    assert result.missing == []
    assert result.matched == result.total == 4


def test_one_system_entity_closes_one_gold():
    """Одна сущность системы закрывает одну эталонную."""
    gold = {"ActRow": [act_row_gold(), act_row_gold()]}

    result = evaluate_extraction(gold, make_kit())

    assert result.missing == ["ActRow:1"]
    assert (result.matched, result.total) == (9, 18)


def test_fin_table_row_with_references_and_pages():
    """Строка финансовой таблицы учитывается со ссылками и страницами."""
    gold = {
        "FinTableRow": [
            {
                "number": "1",
                "name": "Подготовка учебных материалов",
                "unit": "шт.",
                "qty_plan": "2",
                "qty_fact": "2",
                "plan_amount": "3000.00",
                "fact_amount": "3000.00",
                "accepted_amount": "3000.00",
                "amount_group": None,
                "currency": "RUB",
                "doc_refs": [
                    {"kind": "payment_order", "number": "41", "doc_date": "2026-10-20"},
                    {"kind": "labor_statement", "number": "3", "doc_date": "2026-10-25"},
                ],
                "pages": [2, 3],
                "pages_raw": "2-3",
            },
        ]
    }

    result = evaluate_extraction(gold, make_kit())

    assert result.mismatches == []
    assert result.matched == result.total == 13


# --- Ключи и доля без цитаты ---


@pytest.mark.parametrize(("raw", "key"), [("1.", "1"), ("№ 41", "41"), ("К25-174", "k25-174")])
def test_number_key_ignores_dot_sign_and_case(raw, key):
    """Ключ номера не зависит от точки, знака и регистра."""
    assert entity_key(raw) == key


def test_share_of_values_without_quote():
    """Считается доля значений без цитаты."""
    kit = make_kit()
    row = kit.act_rows[0].model_copy(
        update={"price": Sourced(value=None, raw="1 500", evidence=None, status="ungrounded")}
    )

    share = ungrounded_share(kit.model_copy(update={"act_rows": [row]}))

    assert 0 < share < 0.1
    assert ungrounded_share(make_kit()) == 0


def test_each_value_without_quote_counted_once():
    """Каждое значение без цитаты считается один раз."""
    kit = make_kit()
    header = kit.headers[0].model_copy(
        update={"total": Sourced(value=None, raw="3 000", evidence=None, status="ungrounded")}
    )
    _, before = ungrounded_counts(kit)

    counts = ungrounded_counts(kit.model_copy(update={"headers": [header, *kit.headers[1:]]}))

    assert counts == (1, before)


# --- Загрузка эталона ---


def test_one_kit_gold_assembled_from_several_files(tmp_path):
    """Эталон одного пакета собирается из нескольких файлов."""
    (tmp_path / "a.yaml").write_text(
        yaml.safe_dump({"kit": "d1_ok", "DocHeader": [header_gold()]}, allow_unicode=True),
        encoding="utf-8",
    )
    (tmp_path / "b.yaml").write_text(
        yaml.safe_dump({"kit": "d1_ok", "ActRow": [act_row_gold()]}, allow_unicode=True),
        encoding="utf-8",
    )
    (tmp_path / "notes.txt").write_text("не YAML", encoding="utf-8")

    gold = load_extraction_gold(tmp_path)

    assert set(gold) == {"d1_ok"}
    assert set(gold["d1_ok"]) == {"DocHeader", "ActRow"}


def test_without_extraction_gold_folder_it_is_empty(tmp_path):
    """Без папки эталона извлечения он пуст."""
    assert load_extraction_gold(tmp_path / "missing") == {}
