import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from auditor.models import Compared, Evidence, Finding, NormRef, Report
from auditor.report.kinds import document_kinds
from eval import run as eval_run
from eval.detection import CheckRow, KitEval, by_check
from tests.factories import make_kit

KIT = make_kit()
PAGES = sum(len(document.pages) for document in KIT.documents)
ACCEPTED = "принятые пакеты без неподтверждённых замечаний"
ACT_ID = next(doc_id for doc_id, kind in document_kinds(KIT).items() if kind == "act")
KINDS = {ACT_ID: "act"}
GOLD = {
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


def finding(finding_id: str, bucket: Any = "findings") -> Finding:
    evidence = Evidence(doc_id=ACT_ID, page=2, quote="1", channel="text")
    return Finding(
        id=finding_id,
        check_id="B02_rows",
        type="B",
        message="Расхождение.",
        severity="high",
        bucket=bucket,
        confidence=1.0,
        compared=[Compared(label="Сторона", value="1", evidence=evidence)] * 2,
        norm=NormRef(source="inconsistency", ref=None, quote=None),
    )


def report(*findings: Finding) -> Report:
    return Report(
        kit_id="k",
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        model="m",
        findings=list(findings),
        skipped=[],
        timings={"checks": 0.5, "report": 0.25},
    )


def kit(
    name: str,
    accepted: bool,
    *findings: Finding,
    extra: int = 0,
    silent: tuple[Finding, ...] = (),
) -> KitEval:
    golds = [] if accepted else eval_run.load_gold_records([GOLD | {"kit": name}])
    extras = eval_run.load_gold_records(
        [GOLD | {"id": f"{name}-EX-{number}", "kit": name} for number in range(extra)]
    )
    return KitEval(
        name=name,
        gold=golds,
        extra=extras,
        report=report(*findings).model_copy(update={"silent": list(silent)}),
        kinds=KINDS,
        accepted=accepted,
        kit=KIT,
    )


# --- Источники комплектов ---


def test_kit_assembled_from_contract_and_kit_folder(tmp_path):
    """Комплект собирается из договора и папки пакета."""
    root = tmp_path / "original"
    (root / "Договор 1" / "С ошибками").mkdir(parents=True)
    (root / "Договор 1" / "Договор 1.pdf").write_bytes(b"%PDF contract")
    (root / "Договор 1" / "С ошибками" / "Акт.pdf").write_bytes(b"%PDF act")
    entry = {"contract": "Договор 1/Договор 1.pdf", "package": "Договор 1/С ошибками"}

    kit_dir = eval_run.assemble(root, entry, tmp_path / "work" / "d1_err")

    names = sorted(path.name for path in kit_dir.rglob("*.pdf"))
    assert names == ["Акт.pdf", "Договор 1.pdf"]


def test_amendments_copied_into_kit(tmp_path):
    """Допсоглашения из поля `amendments` копируются в комплект рядом с договором."""
    root = tmp_path / "original"
    (root / "Договор 1" / "Принятый").mkdir(parents=True)
    (root / "Договор 1" / "Договор 1.pdf").write_bytes(b"%PDF contract")
    (root / "Договор 1" / "ds_1.pdf").write_bytes(b"%PDF amendment")
    (root / "Договор 1" / "Принятый" / "Акт.pdf").write_bytes(b"%PDF act")
    entry = {
        "contract": "Договор 1/Договор 1.pdf",
        "package": "Договор 1/Принятый",
        "amendments": ["Договор 1/ds_1.pdf"],
    }

    kit_dir = eval_run.assemble(root, entry, tmp_path / "work" / "d1_ok")

    names = sorted(path.name for path in kit_dir.rglob("*.pdf"))
    assert names == ["ds_1.pdf", "Акт.pdf", "Договор 1.pdf"]


def test_missing_amendment_warns_and_kit_still_assembled(tmp_path, capsys):
    """Допсоглашения нет на диске: предупреждение с путём, комплект собирается без него."""
    root = tmp_path / "original"
    (root / "Договор 1" / "Принятый").mkdir(parents=True)
    (root / "Договор 1" / "Договор 1.pdf").write_bytes(b"%PDF contract")
    (root / "Договор 1" / "Принятый" / "Акт.pdf").write_bytes(b"%PDF act")
    entry = {
        "contract": "Договор 1/Договор 1.pdf",
        "package": "Договор 1/Принятый",
        "amendments": ["Договор 1/ds_9.pdf"],
    }

    kit_dir = eval_run.assemble(root, entry, tmp_path / "work" / "d1_ok")

    names = sorted(path.name for path in kit_dir.rglob("*.pdf"))
    assert names == ["Акт.pdf", "Договор 1.pdf"]
    assert "ds_9.pdf" in capsys.readouterr().err


def test_missing_paths_named_in_error(tmp_path):
    """Пути, которых нет, названы в ошибке."""
    entry = {"contract": "Договор 9/Договор 9.pdf", "package": "Договор 9/С ошибками"}

    with pytest.raises(FileNotFoundError, match="Договор 9"):
        eval_run.assemble(tmp_path, entry, tmp_path / "work" / "d9_err")


def test_synthetic_kits_take_their_own_gold(tmp_path):
    """Синтетические комплекты берут свой эталон."""
    for name, records in (("mini_clean", []), ("mini_err", [GOLD | {"kit": "mini_err"}])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "gold.yaml").write_text(
            yaml.safe_dump(records, allow_unicode=True), encoding="utf-8"
        )

    sources = eval_run.discover(tmp_path, kits_file=None, gold_file=None)

    assert [(s.name, s.accepted, len(s.gold)) for s in sources] == [
        ("mini_clean", True, 0),
        ("mini_err", False, 1),
    ]


def test_real_kits_taken_from_kits_yaml_and_shared_gold():
    """Настоящие пакеты берутся из kits.yaml и общего эталона."""
    root = Path(__file__).parents[2]
    sources = eval_run.discover(
        root / "data" / "original",
        kits_file=root / "eval" / "kits.yaml",
        gold_file=root / "eval" / "gold" / "findings.yaml",
    )

    by_name = {source.name: source for source in sources}
    assert set(by_name) == {"d1_err", "d1_ok", "d2_err", "d2_ok", "d3_err", "d3_ok"}
    assert sum(len(source.gold) for source in sources) == 45
    assert by_name["d1_ok"].accepted and not by_name["d1_err"].accepted


# --- Пороги раздела 8 ---


def checks(
    runs: list[list[KitEval]], min_found: int = 1, min_found_findings: int = 1
) -> dict[str, bool]:
    return {
        name: passed for name, passed, _ in eval_run.thresholds(runs, min_found, min_found_findings)
    }


def test_empty_run_not_passed():
    """Пустой прогон не пройден."""
    runs = [[kit("d1_err", False), kit("d1_ok", True)]]

    result = checks(runs)

    assert not result["найдено на пакетах с ошибками"]
    assert not all(result.values())


def test_run_with_finding_and_silent_accepted_kits_passes():
    """Прогон с находкой и тихими принятыми пакетами пройден."""
    runs = [[kit("d1_err", False, finding("f1")), kit("d1_ok", True)]]

    assert all(checks(runs).values())


def test_finding_on_accepted_kit_fails_run():
    """Замечание на принятом пакете проваливает прогон."""
    runs = [[kit("d1_err", False, finding("f1")), kit("d1_ok", True, finding("f2"))]]

    assert not checks(runs)[ACCEPTED]


def test_manual_entry_on_accepted_kit_does_not_fail_run():
    """Запись вручную на принятом пакете прогон не проваливает."""
    runs = [
        [kit("d1_err", False, finding("f1")), kit("d1_ok", True, finding("m1", bucket="manual"))]
    ]

    assert checks(runs)[ACCEPTED]


def test_confirmed_finding_on_accepted_kit_does_not_fail_run():
    """Запись на принятом пакете, внесённая в находки сверх эталона, прогон не проваливает."""
    runs = [[kit("d1_err", False, finding("f1")), kit("d1_ok", True, finding("f2"), extra=1)]]

    assert checks(runs)[ACCEPTED]


def test_accepted_threshold_note_counts_confirmed_and_unconfirmed():
    """Пояснение к порогу называет неподтверждённые и подтверждённые записи."""
    accepted = kit("d1_ok", True, finding("f2"), finding("f3"), extra=1)
    runs = [[kit("d1_err", False, finding("f1")), accepted]]

    notes = {name: note for name, _, note in eval_run.thresholds(runs, 1)}

    assert notes[ACCEPTED] == (
        "неподтверждённых записей в списке «Замечания» на принятых пакетах: 1, подтверждённых: 1"
    )


def test_worst_run_decides_accepted_threshold():
    """Порог по принятым пакетам считается по худшему из прогонов."""
    clean = [kit("d1_err", False, finding("f1")), kit("d1_ok", True)]
    noisy = [kit("d1_err", False, finding("f1")), kit("d1_ok", True, finding("f2"))]

    assert not checks([clean, noisy])[ACCEPTED]


# --- Записи принятых пакетов для сверки с документами ---


def test_unconfirmed_records_on_accepted_kits_listed_by_list():
    """Неподтверждённые записи принятых пакетов перечислены по спискам отчёта."""
    accepted = kit(
        "d1_ok",
        True,
        finding("f2"),
        finding("m1", bucket="manual"),
        silent=(finding("s1"),),
    )

    lines = eval_run.accepted_review([kit("d1_err", False, finding("f1")), accepted])

    assert lines == [
        "- d1_ok, «Замечания»: B02_rows, акт, стр. 2: Расхождение.",
        "- d1_ok, «Проверить вручную»: B02_rows, акт, стр. 2: Расхождение.",
        "- d1_ok, silent: B02_rows, акт, стр. 2: Расхождение.",
    ]


def test_confirmed_records_not_listed_for_review():
    """Подтверждённая запись принятого пакета в список для сверки не попадает."""
    lines = eval_run.accepted_review([kit("d1_ok", True, finding("f2"), extra=1)])

    assert lines == []


# --- Таблица «проверка → режим → найдено из эталона» ---


def test_check_table_counts_gold_found_and_records():
    """Таблица проверок считает найденные эталонные и записи на пакетах обоих видов."""
    kits = [
        kit("d1_err", False, finding("f1")),
        kit("d1_ok", True, finding("f2"), finding("f3"), extra=1),
    ]

    rows = {row.check: row for row in by_check(kits, {"B02_rows": "silent", "B03_rows": "on"})}

    assert rows["B02_rows"] == CheckRow(
        check="B02_rows",
        mode="silent",
        gold_total=1,
        found=1,
        found_outside=0,
        error_records=1,
        accepted_records=2,
        accepted_unconfirmed=1,
    )
    assert rows["B03_rows"] == CheckRow("B03_rows", "on", 0, 0, 0, 0, 0, 0)


def test_check_table_and_review_list_agree_on_unconfirmed():
    """Таблица проверок и список для сверки сверяют записи с находками сверх эталона по спискам."""
    accepted = kit(
        "d1_ok", True, finding("f2"), finding("f3"), finding("m1", bucket="manual"), extra=1
    )

    [row] = by_check([accepted], {"B02_rows": "silent"})

    assert row.accepted_unconfirmed == len(eval_run.accepted_review([accepted])) == 1


def test_check_table_counts_silent_records():
    """Записи режима silent тоже закрывают эталон: по ним решают, включать ли правило."""
    kits = [kit("d1_err", False, silent=(finding("s1"),))]

    [row] = by_check(kits, {"B02_rows": "silent"})

    assert (row.found, row.error_records) == (1, 1)


def test_check_table_counts_gold_outside_core_separately():
    """Эталонное вне ядра, закрытое по типу, считается отдельно от своего кода."""
    gold = eval_run.load_gold_records([GOLD | {"id": "Д1-EX", "core": False, "check_id": None}])
    kits = [dataclasses.replace(kit("d1_err", False, finding("f1")), gold=gold)]

    [row] = by_check(kits, {"B02_rows": "silent"})

    assert (row.found, row.found_outside, row.gold_total) == (0, 1, 0)


def test_check_table_lists_gold_codes_without_check():
    """Код эталона, для которого проверки нет, стоит в таблице отдельной строкой."""
    gold = eval_run.load_gold_records([GOLD | {"id": "Д1-04", "check_id": "C01"}])
    kits = [dataclasses.replace(kit("d1_err", False), gold=gold)]

    rows = {row.check: row for row in by_check(kits, {"B02_rows": "silent"})}

    assert rows["C01"] == CheckRow("C01", "нет проверки", 1, 0, 0, 0, 0, 0)


# --- Время на страницу ---


def with_timings(item: KitEval, timings: dict[str, float]) -> KitEval:
    return dataclasses.replace(item, report=item.report.model_copy(update={"timings": timings}))


def test_timings_per_page_and_500_page_estimate():
    """Время по стадиям пересчитано на страницу и на комплект в 500 страниц."""
    runs = [[kit("d1_err", False, finding("f1"))]]

    lines = eval_run.timings(runs)

    per_page = 0.5 / PAGES
    assert f"| checks | 0.5 | {per_page:.3f} | {per_page * 500 / 60:.1f} |" in lines
    total = 0.75 * 500 / PAGES / 60
    assert any(
        f"оценка для 500 страниц {total:.1f} мин при цели заказчика 30 мин" in line
        for line in lines
    )
    assert not any("выше цели" in line for line in lines)


def test_estimate_above_target_names_slowest_stage():
    """Если оценка выше цели, названа стадия, которая тратит больше всего времени."""
    slow = with_timings(kit("d1_err", False), {"extract": 70.0, "checks": 0.5})

    lines = eval_run.timings([[slow]])

    minutes = 70.0 * 500 / PAGES / 60
    assert (
        f"- Оценка выше цели: дольше всех стадия extract, {minutes:.1f} мин на 500 страниц."
        in lines
    )


def test_timings_without_page_count_skip_estimate():
    """Без числа страниц пересчёт на страницу не выполняется."""
    blind = dataclasses.replace(kit("d1_err", False), kit=None)

    lines = eval_run.timings([[blind]])

    assert "Число страниц неизвестно: пересчёт на страницу не выполнен." in lines


def test_stability_is_fingerprint_intersection_over_union():
    """Устойчивость считается как пересечение отпечатков к объединению."""
    runs = [
        [kit("d1_err", False, finding("a"), finding("b"))],
        [kit("d1_err", False, finding("a"), finding("c"))],
    ]

    # Во всех прогонах только «a» из трёх отпечатков: 1/3.
    assert eval_run.stability(runs) == pytest.approx(1 / 3)
    assert not checks(runs)["устойчивость не ниже 90 %"]


# --- Команда ---


def test_command_prints_metrics_table(tmp_path, monkeypatch, capsys):
    """Команда печатает таблицу метрик."""
    for name, records in (("mini_clean", []), ("mini_err", [GOLD | {"kit": "mini_err"}])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "gold.yaml").write_text(
            yaml.safe_dump(records, allow_unicode=True), encoding="utf-8"
        )

    def fake(kit_dir: Path, out_dir: Path, rules_path: Path | None):
        found = [] if kit_dir.name == "mini_clean" else [finding("f1")]
        return report(*found), KIT

    monkeypatch.setattr(eval_run, "run_kit", fake)

    silent = Path(__file__).parents[1] / "fixtures" / "rules_silent.yaml"
    code = eval_run.main(
        [
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
            "--rules",
            str(silent),
            "--min-found-findings",
            "1",
        ]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "Полнота" in out and "Точность" in out
    assert "mini_err" in out
    assert "| B02_rows | silent | 1 из 1 | 0 | 1 | 0 | 0 |" in out
    assert "| B03_calculation | silent | 0 из 0 | 0 | 0 | 0 | 0 |" in out
    assert "Неподтверждённых записей на принятых пакетах нет." in out
    assert "ПРОЙДЕН" in out


def test_empty_command_run_returns_code_1(tmp_path, monkeypatch, capsys):
    """Пустой прогон команды возвращает код 1."""
    (tmp_path / "mini_err").mkdir()
    (tmp_path / "mini_err" / "gold.yaml").write_text(
        yaml.safe_dump([GOLD | {"kit": "mini_err"}], allow_unicode=True), encoding="utf-8"
    )
    monkeypatch.setattr(eval_run, "run_kit", lambda kit_dir, out_dir, rules_path: (report(), KIT))

    code = eval_run.main([str(tmp_path), "--out", str(tmp_path / "out")])

    assert code == 1
    assert "НЕ ПРОЙДЕН" in capsys.readouterr().out


def test_runs_flag_repeats_run_without_cache_and_prints_spread(tmp_path, monkeypatch, capsys):
    """Ключ runs повторяет прогон без кеша и печатает разброс."""
    (tmp_path / "mini_err").mkdir()
    (tmp_path / "mini_err" / "gold.yaml").write_text(
        yaml.safe_dump([GOLD | {"kit": "mini_err"}], allow_unicode=True), encoding="utf-8"
    )
    caches = []

    def fake(kit_dir: Path, out_dir: Path, rules_path: Path | None):
        import os

        caches.append(os.environ.get("LLM_CACHE"))
        return report(finding("f1")), KIT

    monkeypatch.setattr(eval_run, "run_kit", fake)

    eval_run.main([str(tmp_path), "--out", str(tmp_path / "out"), "--runs", "3"])

    out = capsys.readouterr().out
    assert caches == ["off", "off", "off"]
    assert "Разброс" in out and "Устойчивость" in out


def test_kit_run_error_named_with_code_2(tmp_path, monkeypatch, capsys):
    """Ошибка прогона пакета названа с кодом 2."""
    from auditor.pipeline import PipelineError

    (tmp_path / "mini_err").mkdir()
    (tmp_path / "mini_err" / "gold.yaml").write_text("[]", encoding="utf-8")

    def broken(kit_dir: Path, out_dir: Path, rules_path: Path | None):
        raise PipelineError("Стадия auditor.extract.run ещё не написана.")

    monkeypatch.setattr(eval_run, "run_kit", broken)

    code = eval_run.main([str(tmp_path), "--out", str(tmp_path / "out")])

    err = capsys.readouterr().err
    assert code == 2
    assert "mini_err" in err and "extract.run" in err


# --- Извлечение и сопоставление ---


def one_kit(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "mini_err").mkdir()
    (tmp_path / "mini_err" / "gold.yaml").write_text(
        yaml.safe_dump([GOLD | {"kit": "mini_err"}], allow_unicode=True), encoding="utf-8"
    )
    monkeypatch.setattr(
        eval_run, "run_kit", lambda kit_dir, out_dir, rules_path: (report(finding("f1")), KIT)
    )
    return tmp_path


def test_without_extraction_gold_and_pairs_sections_say_so(tmp_path, monkeypatch, capsys):
    """Без эталона извлечения и пар разделы об этом говорят."""
    root = one_kit(tmp_path, monkeypatch)

    code = eval_run.main(
        [
            str(root),
            "--out",
            str(tmp_path / "out"),
            "--extraction-gold",
            str(tmp_path / "нет"),
            "--pairs",
            str(tmp_path / "нет.yaml"),
            # Настройки с min_found 1: у одного сгенерированного пакета одна находка.
            "--rules",
            str(Path(__file__).parents[1] / "fixtures" / "rules_silent.yaml"),
            "--min-found-findings",
            "1",
        ]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "## Извлечение" in out and "Эталон извлечения не найден" in out
    assert "Значений без цитаты (`ungrounded`): 0 из" in out
    assert "## Сопоставление" in out and "Набор пар не найден" in out
    assert out.index("## Сопоставление") < out.index("## Пороги раздела 8")


def test_extraction_gold_and_pairs_set_give_metrics(tmp_path, monkeypatch, capsys):
    """Эталон извлечения и набор пар дают метрики."""
    (tmp_path / "data").mkdir()
    root = one_kit(tmp_path / "data", monkeypatch)
    gold_dir = tmp_path / "extraction"
    gold_dir.mkdir()
    header = {"kind": "invoice", "number": "9", "total": "3500.00"}
    (gold_dir / "mini_err.yaml").write_text(
        yaml.safe_dump({"kit": "mini_err", "DocHeader": [header]}, allow_unicode=True),
        encoding="utf-8",
    )
    pairs = tmp_path / "pairs.yaml"
    pairs.write_text(
        yaml.safe_dump(
            {
                "pairs": [
                    {
                        "kit": "mini_err",
                        "kind": "calc_act",
                        "left": "1",
                        "right": "1",
                        "same": True,
                    },
                    {"kit": "mini_err", "kind": "calc_act", "left": "1", "right": "2"},
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    eval_run.main(
        [
            str(root),
            "--out",
            str(tmp_path / "out"),
            "--extraction-gold",
            str(gold_dir),
            "--pairs",
            str(pairs),
        ]
    )

    out = capsys.readouterr().out
    assert "| mini_err | 2/3 = 67% | 0 |" in out
    assert "DocHeader: 2 из 3" in out
    assert "DocHeader:invoice total: эталон 3500.00, система 3000.00" in out
    assert "| 2 | 1/1 = 100%" in out
    assert "mini_err calc_act 1 → 2" in out


FINDINGS_FOUND = "найдено в списке «Замечания» на пакетах с ошибками"


def test_found_only_in_manual_list_fails_findings_threshold():
    """Эталон найден только записью «вручную»: порог по «Замечаниям» не пройден."""
    runs = [[kit("d1_err", False, finding("f1", bucket="manual")), kit("d1_ok", True)]]

    result = checks(runs)

    assert result["найдено на пакетах с ошибками"]
    assert not result[FINDINGS_FOUND]


def test_findings_threshold_has_default_eight():
    """По умолчанию порог по «Замечаниям» равен 8: одной находки мало."""
    runs = [[kit("d1_err", False, finding("f1")), kit("d1_ok", True)]]

    passed = {name: ok for name, ok, _ in eval_run.thresholds(runs, 1)}

    assert eval_run.MIN_FOUND_FINDINGS == 8
    assert not passed[FINDINGS_FOUND]


def test_stability_of_findings_list_ignores_manual_records():
    """Устойчивость по «Замечаниям» не учитывает меняющиеся записи «вручную»."""
    runs = [
        [kit("d1_err", False, finding("a"), finding("b", bucket="manual"))],
        [kit("d1_err", False, finding("a"), finding("c", bucket="manual"))],
    ]

    assert eval_run.stability(runs, "findings") == pytest.approx(1.0)
    assert eval_run.stability(runs) == pytest.approx(1 / 3)
