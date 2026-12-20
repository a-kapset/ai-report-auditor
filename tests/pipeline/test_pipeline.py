import json
import logging
from pathlib import Path

import httpx2
import pytest
from pydantic import BaseModel

from auditor import checks, extract, ingest, llm, match, pipeline
from auditor.checks import registry
from auditor.config import Settings
from auditor.llm import LLMClient
from auditor.models import Kit, Report, SkippedCheck

FULL_STAGES = {"ingest", "classify", "extract", "match", "checks", "report"}


def kit_out(out_dir: Path, kit: Kit) -> Path:
    return out_dir / kit.kit_id


# --- Источник комплекта ---


def test_kit_json_skips_parse_extraction_and_matching(stages, kit_min_path, tmp_path):
    """kit_json не запускает разбор, извлечение и сопоставление."""
    stages.extraction_allowed = False

    report = pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    assert report.kit_id == stages.kit.kit_id


def test_kit_json_in_output_folder_matches_input(stages, kit_min, kit_min_path, tmp_path):
    """kit_json в папке вывода совпадает с входным."""
    out_dir = tmp_path / "out"

    pipeline.run(None, out_dir, kit_json=kit_min_path)

    written = (kit_out(out_dir, kit_min) / "kit.json").read_text(encoding="utf-8")
    assert Kit.model_validate_json(written) == kit_min


def test_kit_json_passes_links_from_file_to_checks(stages, kit_min, kit_min_path, tmp_path):
    """kit_json передаёт проверкам связи из файла."""
    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    assert stages.checked_kit is not None
    assert stages.checked_kit.links == kit_min.links


def test_missing_kit_json_gives_error(stages, tmp_path):
    """kit_json, которого нет, даёт ошибку."""
    with pytest.raises(pipeline.PipelineError, match="missing.json"):
        pipeline.run(None, tmp_path / "out", kit_json=tmp_path / "missing.json")


def test_off_schema_kit_json_gives_error(stages, tmp_path):
    """kit_json не по схеме даёт ошибку."""
    broken = tmp_path / "broken.json"
    broken.write_text('{"kit_id": "x"}', encoding="utf-8")

    with pytest.raises(pipeline.PipelineError, match="broken.json"):
        pipeline.run(None, tmp_path / "out", kit_json=broken)


@pytest.mark.parametrize(("use_dir", "use_json"), [(True, True), (False, False)])
def test_exactly_one_kit_source_required(
    stages, kit_dir, kit_min_path, tmp_path, use_dir, use_json
):
    """Нужен ровно один источник комплекта."""
    with pytest.raises(pipeline.PipelineError):
        pipeline.run(
            kit_dir if use_dir else None,
            tmp_path / "out",
            kit_json=kit_min_path if use_json else None,
        )


# --- Полный прогон по папке ---


def test_all_pdfs_in_folder_parsed_including_nested(stages, kit_dir, tmp_path):
    """Разбираются все PDF папки, включая вложенные."""
    pipeline.run(kit_dir, tmp_path / "out")

    expected = {kit_dir / "act.pdf", kit_dir / "invoice.PDF", kit_dir / "contract" / "tz.pdf"}
    assert set(stages.parsed_paths) == expected
    assert len(stages.parsed_paths) == len(expected)


def test_extraction_gets_all_parsed_documents(stages, kit_dir, tmp_path):
    """Извлечение получает все разобранные документы."""
    pipeline.run(kit_dir, tmp_path / "out")

    assert sorted(doc.path for doc in stages.extracted_docs) == sorted(stages.parsed_paths)


def test_folder_without_pdfs_gives_error(stages, tmp_path):
    """Папка без PDF даёт ошибку."""
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "notes.txt").write_text("не PDF", encoding="utf-8")

    with pytest.raises(pipeline.PipelineError, match="PDF"):
        pipeline.run(empty, tmp_path / "out")


def test_missing_folder_gives_error(stages, tmp_path):
    """Папка, которой нет, даёт ошибку."""
    with pytest.raises(pipeline.PipelineError, match="nowhere"):
        pipeline.run(tmp_path / "nowhere", tmp_path / "out")


def test_matching_links_written_to_kit_json(stages, kit_dir, link, tmp_path):
    """Связи сопоставления записаны в kit_json."""
    out_dir = tmp_path / "out"

    pipeline.run(kit_dir, out_dir)

    written = (kit_out(out_dir, stages.kit) / "kit.json").read_text(encoding="utf-8")
    assert Kit.model_validate_json(written).links == [link]


def test_checks_get_kit_with_links(stages, kit_dir, link, tmp_path):
    """Проверки получают комплект со связями."""
    pipeline.run(kit_dir, tmp_path / "out")

    assert stages.checked_kit is not None
    assert stages.checked_kit.links == [link]


def test_unready_stage_named_in_error(stages, kit_dir, tmp_path, monkeypatch):
    """Неготовая стадия названа в ошибке."""
    monkeypatch.delattr(ingest, "parse", raising=False)

    with pytest.raises(pipeline.PipelineError, match=r"ingest\.parse"):
        pipeline.run(kit_dir, tmp_path / "out")


def test_missing_match_stage_runs_without_links(stages, kit_dir, tmp_path, monkeypatch, caplog):
    """Без стадии match.link прогон идёт без связей, предупреждает и пишет это в журнал."""
    monkeypatch.delattr(match, "link", raising=False)

    with caplog.at_level(logging.WARNING, logger="auditor.pipeline"):
        result = pipeline.run(kit_dir, tmp_path / "out")

    assert stages.checked_kit is not None
    assert stages.checked_kit.links == []
    assert "match" in result.timings
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("match.link" in message for message in warnings)
    journal = kit_out(tmp_path / "out", stages.kit) / "run.jsonl"
    events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    missing = [event for event in events if event["event"] == "stage_missing"]
    assert [(event["stage"], event["function"]) for event in missing] == [("match", "match.link")]


def test_link_checks_skipped_with_reason_when_match_stage_missing(
    stages, kit_dir, tmp_path, monkeypatch
):
    """Без сопоставления проверки, которым нужны связи, попадают в пропуски с причиной."""
    monkeypatch.delattr(match, "link", raising=False)
    monkeypatch.setattr(checks, "run", registry.run)

    result = pipeline.run(kit_dir, tmp_path / "out")

    reasons = {skipped.check_id: skipped.reason for skipped in result.skipped}
    assert reasons["B02_rows"] == "нет связей между документами"
    # B03 без связей судит о составе строк документа целиком (запись «вручную»).
    assert "B03_calculation" not in reasons


def test_other_missing_stage_still_stops_run(stages, kit_dir, tmp_path, monkeypatch):
    """Без извлечения прогон останавливается до разбора: пропустить можно только сопоставление."""
    monkeypatch.delattr(extract, "run", raising=False)

    with pytest.raises(pipeline.PipelineError, match=r"extract\.run"):
        pipeline.run(kit_dir, tmp_path / "out")

    assert stages.parsed_paths == []


# --- Настройки ---


@pytest.mark.parametrize("rules_path", [None, Path("tests/fixtures/rules_on.yaml")])
def test_settings_from_rules_path_reach_checks(stages, kit_min_path, tmp_path, rules_path):
    """Настройки из rules_path доходят до проверок."""
    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path, rules_path=rules_path)

    assert stages.checked_rules.path == rules_path


# --- Выходные файлы ---


def test_run_writes_machine_output_to_kit_folder(stages, kit_min, kit_min_path, tmp_path):
    """Прогон пишет машинный вывод в папку комплекта."""
    out_dir = tmp_path / "out"

    pipeline.run(None, out_dir, kit_json=kit_min_path)

    names = {path.name for path in kit_out(out_dir, kit_min).iterdir()}
    assert {"findings.json", "kit.json", "findings.csv", "run.jsonl"} <= names


def test_findings_json_passes_report_schema_and_matches_result(
    stages, kit_min, kit_min_path, make_finding, tmp_path
):
    """findings.json проходит схему Report и совпадает с результатом."""
    out_dir = tmp_path / "out"
    doc_id = kit_min.documents[0].doc_id
    stages.result.findings = [make_finding(doc_id, 1, finding_id="f1")]

    report = pipeline.run(None, out_dir, kit_json=kit_min_path)

    written = (kit_out(out_dir, kit_min) / "findings.json").read_text(encoding="utf-8")
    assert Report.model_validate_json(written) == report
    assert [finding.id for finding in report.findings] == ["f1"]


def test_silent_entries_and_skips_saved_in_report(
    stages, kit_min, kit_min_path, make_finding, tmp_path
):
    """Записи silent и пропуски сохраняются в отчёте."""
    doc_id = kit_min.documents[0].doc_id
    stages.result.silent = [make_finding(doc_id, 1, finding_id="s1")]
    stages.result.skipped = [SkippedCheck(check_id="B01_totals", reason="нет счёта")]

    report = pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    assert [finding.id for finding in report.silent] == ["s1"]
    assert report.findings == []
    assert report.skipped == stages.result.skipped


def test_model_taken_from_llm_model(stages, kit_min_path, tmp_path):
    """Модель берётся из llm_model."""
    report = pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    assert report.model == "test-model"


# --- Время стадий и журнал ---


def test_time_recorded_for_each_stage_of_full_run(stages, kit_dir, tmp_path):
    """Время записано для каждой стадии полного прогона."""
    report = pipeline.run(kit_dir, tmp_path / "out")

    assert set(report.timings) == FULL_STAGES
    assert all(seconds >= 0 for seconds in report.timings.values())


def test_run_by_kit_json_times_only_checks_and_report(stages, kit_min_path, tmp_path):
    """Прогон по kit_json замеряет только проверки и отчёт."""
    report = pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    assert set(report.timings) == {"checks", "report"}


def test_run_journal_contains_stage_times_and_silent_entries(
    stages, kit_dir, make_finding, tmp_path
):
    """Журнал прогона содержит время стадий и записи silent."""
    out_dir = tmp_path / "out"
    doc_id = stages.kit.documents[0].doc_id
    stages.result.silent = [make_finding(doc_id, 1, finding_id="s1")]

    pipeline.run(kit_dir, out_dir)

    lines = (kit_out(out_dir, stages.kit) / "run.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    assert {event["stage"] for event in events if event["event"] == "stage"} == FULL_STAGES
    assert [event["finding"]["id"] for event in events if event["event"] == "silent"] == ["s1"]


# --- Вызовы модели в журнале прогона ---


class Answer(BaseModel):
    total: int


def llm_client(tmp_path: Path, journal: Path) -> LLMClient:
    def reply(request: httpx2.Request) -> httpx2.Response:
        message = {"role": "assistant", "content": '{"total": 1}'}
        choice = {"index": 0, "finish_reason": "stop", "message": message}
        body = {
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [choice],
        }
        return httpx2.Response(200, json=body)

    settings = Settings(llm_model="qwen/test", cache_dir=tmp_path / "cache", llm_cache=False)
    return LLMClient(
        settings, transport=httpx2.MockTransport(reply), max_retries=0, journal=journal
    )


@pytest.fixture
def asking_extract(stages, tmp_path, monkeypatch):
    """Стадия извлечения, которая один раз спрашивает модель; журнал клиента во временной папке."""
    journal = tmp_path / "calls.jsonl"
    llm.set_client(llm_client(tmp_path, journal))
    original = stages.extract

    def extract_with_model(docs, segments):
        llm.ask_all([llm.Request(Answer, "Ты извлекаешь данные.", "Итог?", tag="extract.test")])
        return original(docs, segments)

    monkeypatch.setattr(extract, "run", extract_with_model)
    yield journal
    llm.set_client(None)


def test_run_journal_contains_model_calls(stages, asking_extract, kit_dir, tmp_path):
    """Журнал прогона содержит вызовы модели."""
    out_dir = tmp_path / "out"

    pipeline.run(kit_dir, out_dir)

    lines = (kit_out(out_dir, stages.kit) / "run.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    assert [event["tag"] for event in events if event["event"] == "llm"] == ["extract.test"]


def test_run_journal_excludes_calls_of_previous_runs(stages, asking_extract, kit_dir, tmp_path):
    """Журнал прогона не берёт вызовы прошлых прогонов."""
    asking_extract.write_text(
        '{"event": "llm", "tag": "old.run", "ts": "2026-01-01T00:00:00+00:00"}\n'
    )
    out_dir = tmp_path / "out"

    pipeline.run(kit_dir, out_dir)

    lines = (kit_out(out_dir, stages.kit) / "run.jsonl").read_text(encoding="utf-8").splitlines()
    tags = [json.loads(line).get("tag") for line in lines]
    assert "old.run" not in tags
    assert "extract.test" in tags


# --- Ошибки настроек ---


def test_missing_settings_file_gives_clear_error(kit_min_path, tmp_path):
    """Отсутствие файла настроек даёт понятную ошибку."""
    with pytest.raises(pipeline.PipelineError, match="nope.yaml"):
        pipeline.run(
            None, tmp_path / "out", kit_json=kit_min_path, rules_path=tmp_path / "nope.yaml"
        )


def test_off_schema_settings_give_clear_error(kit_min_path, tmp_path):
    """Настройки не по схеме дают понятную ошибку."""
    rules = tmp_path / "bad.yaml"
    rules.write_text('common: {}\nchecks:\n  X00_demo: {mode: "maybe"}\n', encoding="utf-8")

    with pytest.raises(pipeline.PipelineError, match="bad.yaml"):
        pipeline.run(None, tmp_path / "out", kit_json=kit_min_path, rules_path=rules)
