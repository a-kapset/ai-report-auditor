from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from auditor.models import Compared, Evidence, Finding, NormRef, Report
from eval.detection import (
    Gold,
    KitEval,
    gold_from_record,
    load_gold,
    match_kit,
    summarize,
)
from eval.stats import wilson

KINDS = {
    "act00001": "act",
    "inv00001": "invoice",
    "fin00001": "fin_report",
    "co000001": "content_report",
}


def gold(
    gold_id: str, doc: str = "акт", page: Any = 2, check: str | None = "B02", **fields: Any
) -> Gold:
    record = {
        "id": gold_id,
        "kit": "d1_err",
        "doc": doc,
        "page": page,
        "type": fields.pop("type", check[0] if check else "D"),
        "channel": "text",
        "basis": "С",
        "text": "Тестовое замечание",
        "core": fields.pop("core", check is not None),
        "check_id": check,
    }
    return gold_from_record(record | fields)


def finding(
    finding_id: str,
    *places: tuple[str, int],
    check: str = "B02_rows",
    bucket: Any = "findings",
    type_: Any = None,
) -> Finding:
    sides = [
        Compared(
            label="Сторона",
            value="1",
            evidence=Evidence(doc_id=doc_id, page=page, quote="1", channel="text"),
        )
        for doc_id, page in places
    ] or [Compared(label="Сторона", value=None, evidence=None)]
    return Finding(
        id=finding_id,
        check_id=check,
        type=cast(Any, type_ or check[0]),
        message="Расхождение.",
        severity="high",
        bucket=bucket,
        confidence=1.0,
        compared=sides,
        norm=NormRef(source="contract", ref="п. 1", quote=None),
    )


def report(findings=(), silent=()) -> Report:
    return Report(
        kit_id="k",
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        model="m",
        findings=list(findings),
        silent=list(silent),
        skipped=[],
        timings={"checks": 0.5, "report": 0.25},
    )


def kit_eval(golds, findings=(), silent=(), extra=(), name="d1_err", accepted=False) -> KitEval:
    return KitEval(
        name=name,
        gold=list(golds),
        extra=list(extra),
        report=report(findings, silent),
        kinds=KINDS,
        accepted=accepted,
    )


# --- Сопоставление один к одному ---


def test_finding_matches_by_check_document_and_page():
    """Замечание совпадает по проверке, документу и странице."""
    result = match_kit([gold("g1")], [], [finding("f1", ("act00001", 2))], KINDS)

    assert [(m.gold.id, m.finding.id) for m in result.matched] == [("g1", "f1")]
    assert result.missed == []


@pytest.mark.parametrize(("page", "matched"), [(1, True), (3, True), (4, False)])
def test_page_compared_with_tolerance_one(page, matched):
    """Страница сравнивается с допуском один."""
    result = match_kit([gold("g1", page=2)], [], [finding("f1", ("act00001", page))], KINDS)

    assert bool(result.matched) is matched


def test_two_findings_on_one_page_do_not_close_one_gold_twice():
    """Два замечания на одной странице не закрывают одно эталонное дважды."""
    findings = [finding("f1", ("act00001", 2)), finding("f2", ("act00001", 2))]

    result = match_kit([gold("g1")], [], findings, KINDS)

    assert len(result.matched) == 1
    assert [f.id for f in result.unmatched] == ["f2"]


def test_nearest_page_chosen_among_candidates():
    """При нескольких кандидатах берётся ближайшая страница."""
    findings = [finding("far", ("act00001", 3)), finding("near", ("act00001", 2))]

    result = match_kit([gold("g1", page=2)], [], findings, KINDS)

    assert [m.finding.id for m in result.matched] == ["near"]
    assert [(g.id, f.id) for g, f in result.ambiguous] == [("g1", "far")]


def test_gold_check_compared_with_id_prefix():
    """Проверка эталона сравнивается с началом идентификатора."""
    result = match_kit(
        [gold("g1", check="B01")], [], [finding("f1", ("act00001", 2), check="B01_totals")], KINDS
    )
    other = match_kit(
        [gold("g1", check="B01")], [], [finding("f1", ("act00001", 2), check="B02_rows")], KINDS
    )

    assert result.matched and not other.matched


def test_gold_outside_core_compared_by_type():
    """Эталон вне ядра сравнивается по типу."""
    outside = gold("g1", check=None, type="D", core=False)

    same_type = match_kit(
        [outside], [], [finding("f1", ("act00001", 2), check="D01_coverage")], KINDS
    )
    other_type = match_kit([outside], [], [finding("f1", ("act00001", 2), check="B02_rows")], KINDS)

    assert same_type.matched and not other_type.matched


def test_gold_without_page_compared_by_document():
    """Эталон без страницы сравнивается по документу."""
    result = match_kit(
        [gold("g1", doc="счёт", page=None, check="B01")],
        [],
        [finding("f1", ("inv00001", 7), check="B01_totals")],
        KINDS,
    )

    assert result.matched


def test_gold_with_several_pages_accepts_any():
    """Эталон с несколькими страницами принимает любую."""
    result = match_kit([gold("g1", page=[2, 6])], [], [finding("f1", ("act00001", 7))], KINDS)

    assert result.matched


def test_page_taken_from_any_comparison_side():
    """Страница берётся у любой стороны сравнения."""
    two_sides = finding("f1", ("inv00001", 1), ("act00001", 2))

    result = match_kit([gold("g1")], [], [two_sides], KINDS)

    assert result.matched


def test_document_of_other_kind_does_not_match():
    """Документ другого вида не совпадает."""
    result = match_kit([gold("g1", doc="фо")], [], [finding("f1", ("act00001", 2))], KINDS)

    assert not result.matched


def test_extra_finding_counted_separately():
    """Находка сверх эталона засчитывается отдельно."""
    extra = gold("x1", doc="счёт", page=None, check="C01")

    result = match_kit(
        [gold("g1")], [extra], [finding("f1", ("inv00001", 1), check="C01_periods")], KINDS
    )

    assert result.matched == []
    assert [m.gold.id for m in result.extra_confirmed] == ["x1"]
    assert result.unmatched == []


# --- Наборы записей и метрики ---


def test_silent_entry_counted_in_its_own_set():
    """Запись silent учтена в своём наборе."""
    evaluated = kit_eval([gold("g1")], silent=[finding("s1", ("act00001", 2))])

    summary = summarize([evaluated])

    assert summary["silent"].found == 1
    assert summary["findings"].found == 0
    assert summary["both"].found == 0


def test_both_lists_include_manual_entries():
    """Оба списка включают записи вручную."""
    findings = [finding("f1", ("act00001", 2), bucket="manual")]

    summary = summarize([kit_eval([gold("g1")], findings)])

    assert summary["findings"].found == 0
    assert summary["both"].found == 1


def test_recall_and_precision_computed_over_all_kits():
    """Полнота и точность считаются по всем пакетам."""
    error_kit = kit_eval([gold("g1"), gold("g2", page=9)], [finding("f1", ("act00001", 2))])
    accepted_kit = kit_eval([], [finding("f2", ("act00001", 1))], name="d1_ok", accepted=True)

    metrics = summarize([error_kit, accepted_kit])["findings"]

    assert (metrics.found, metrics.missed, metrics.records) == (1, 1, 2)
    assert metrics.recall == wilson(1, 2)
    assert metrics.precision == wilson(1, 2)
    assert metrics.accepted_records == 1


def test_breakdown_by_types_contracts_and_core():
    """Разбивка по типам, договорам и ядру."""
    golds = [gold("g1"), gold("g2", check=None, type="D", core=False, page=5)]

    metrics = summarize([kit_eval(golds, [finding("f1", ("act00001", 2))])])["findings"]

    assert metrics.by_type == {"B": (1, 1), "D": (0, 1)}
    assert metrics.by_contract == {"d1": (1, 2)}
    assert metrics.core == (1, 1)


# --- Интервал Уилсона ---


def test_wilson_interval_from_architecture_section_8():
    # 36 найденных из 45 дают интервал примерно 66–89 %.
    """Интервал Уилсона считается по разделу 8 архитектуры."""
    interval = wilson(36, 45)
    assert interval is not None
    low, high = interval

    assert round(low, 2) == 0.66
    assert round(high, 2) == 0.89


def test_interval_without_observations_is_empty():
    """Интервал без наблюдений пустой."""
    assert wilson(0, 0) is None


# --- Загрузка эталона ---


def test_gold_2_1_with_extra_list(tmp_path):
    """Эталон 2.1 читается со списком сверх эталона."""
    path = tmp_path / "findings.yaml"
    record = {
        "id": "Д1-01",
        "kit": "d1_err",
        "doc": "акт",
        "page": 2,
        "type": "B",
        "channel": "text",
        "basis": "С",
        "text": "т",
        "core": True,
        "check_id": "B02",
    }
    path.write_text(
        yaml.safe_dump(
            {"findings": [record], "extra_findings": [record | {"id": "X"}]}, allow_unicode=True
        ),
        encoding="utf-8",
    )

    golds, extra = load_gold(path)

    assert [g.id for g in golds] == ["Д1-01"] and [g.id for g in extra] == ["X"]
    assert golds[0].pages == (2,)


def test_generator_gold_as_plain_list(tmp_path):
    """Эталон генератора читается простым списком."""
    path = tmp_path / "gold.yaml"
    path.write_text(
        yaml.safe_dump(
            [
                {
                    "id": "k-1",
                    "kit": "mini",
                    "doc": "счёт",
                    "page": None,
                    "type": "B",
                    "channel": "text",
                    "basis": "С",
                    "text": "т",
                    "core": True,
                    "check_id": "B01",
                }
            ],
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    golds, extra = load_gold(path)

    assert [g.id for g in golds] == ["k-1"] and extra == []
    assert golds[0].pages == ()


def test_real_gold_is_read():
    """Настоящий эталон читается."""
    golds, extra = load_gold(Path(__file__).parents[2] / "eval" / "gold" / "findings.yaml")

    assert len(golds) == 45
    assert sum(g.core for g in golds) == 34
