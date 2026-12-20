import json
import sys
import time
from pathlib import Path

import pytest

from auditor.checks.registry import REGISTRY
from auditor.config import ROOT, load_rules
from auditor.mcp.tools import ToolInputError, Workspace

KIT_ERR = "tests/fixtures/kit_err.json"
RULES_ON = "tests/fixtures/rules_on.yaml"

SYNTHETIC_KITS = {
    "mini_clean",
    "mini_invoice_sum",
    "mini_act_qty",
    "mini_fin_month",
    "mini_no_payment",
    "mini_photo_dup",
    "mini_photo_swap",
    "mini_no_invoice",
}
"""Комплекты из таблицы data/synthetic/README.md."""


def absolute(path: str) -> Path:
    return Path(path) if Path(path).is_absolute() else ROOT / path


@pytest.fixture
def ws(tmp_path):
    workspace = Workspace(root=ROOT, out=tmp_path / "out")
    yield workspace
    workspace.shutdown()


def wait_finished(ws: Workspace, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = ws.audit_status(job_id)
        if status["state"] != "running":
            return status
        time.sleep(0.2)
    raise AssertionError(f"прогон {job_id} не закончился за {timeout} с")


@pytest.fixture
def run(ws) -> str:
    """Готовый прогон по kit_err.json без модели: путь папки прогона."""
    job = ws.start_audit(KIT_ERR, rules=RULES_ON)
    status = wait_finished(ws, job["job_id"])
    assert status["state"] == "done", status
    return status["run"]


# --- Окружение и комплекты ---


def test_environment_reports_key_presence_without_value(ws, monkeypatch):
    """Агент узнаёт, задан ли ключ модели, но сам ключ в ответ не попадает."""
    monkeypatch.setenv("LLM_API_KEY", "sk-test-secret-value")

    env = ws.environment()

    assert env["model"]["key_set"] is True
    assert "sk-test-secret-value" not in json.dumps(env, ensure_ascii=False)
    assert env["guide"] == "agent/START.md"


def test_environment_without_key_says_so(ws, monkeypatch):
    """Без ключа агент видит это до запуска полной проверки."""
    monkeypatch.setenv("LLM_API_KEY", "")

    assert ws.environment()["model"]["key_set"] is False


def test_synthetic_kits_listed_with_gold(ws):
    """Все восемь сгенерированных комплектов находятся, у каждого есть эталон gold.yaml."""
    kits = ws.list_kits("data/synthetic")["kits"]

    assert {Path(kit["path"]).name for kit in kits} == SYNTHETIC_KITS
    assert all(kit["gold"] for kit in kits)


def test_kit_without_invoice_has_one_pdf_less(ws):
    """В mini_no_invoice по описанию комплекта нет счёта: PDF на один меньше."""
    kits = {Path(kit["path"]).name: kit for kit in ws.list_kits("data/synthetic")["kits"]}

    assert kits["mini_act_qty"]["pdf_files"] == 5
    assert kits["mini_no_invoice"]["pdf_files"] == 4


def test_paths_outside_project_rejected(ws):
    """Путь, который выводит за пределы проекта, отклоняется понятной ошибкой."""
    with pytest.raises(ToolInputError, match="за пределами"):
        ws.list_kits("..")
    with pytest.raises(ToolInputError, match="за пределами"):
        ws.start_audit("/etc")


def test_assembled_kit_copies_contract_and_package(ws):
    """Сборка комплекта копирует договор и папку пакета в out/kits/<имя>/."""
    result = ws.assemble_kit(
        "demo", ["data/synthetic/mini_clean/contract.pdf", "data/synthetic/mini_act_qty"]
    )

    target = ws.out / "kits" / "demo"
    assert (target / "contract.pdf").is_file()
    assert (target / "mini_act_qty" / "act.pdf").is_file()
    assert result["pdf_files"] == 6


def test_assembly_name_must_be_simple(ws):
    """Имя комплекта не может содержать путь."""
    with pytest.raises(ToolInputError, match="Имя"):
        ws.assemble_kit("../x", ["data/synthetic/mini_clean"])


# --- Запуск ---


def test_kit_folder_without_pdf_rejected_before_start(ws):
    """Папка без PDF отклоняется сразу, процесс прогона не запускается."""
    empty = ws.out / "kits" / "empty"
    empty.mkdir(parents=True)

    with pytest.raises(ToolInputError, match="нет PDF"):
        ws.start_audit(str(empty))


def test_kit_json_run_finds_invoice_total_mismatch(ws):
    """Прогон по kit_err.json (счёт 3 500,00 при акте 3 000,00) даёт одно замечание B01."""
    job = ws.start_audit(KIT_ERR, rules=RULES_ON)

    status = wait_finished(ws, job["job_id"])

    assert job["mode"] == "kit_json"
    assert status["state"] == "done"
    assert status["summary"]["findings"] == 1
    assert status["summary"]["manual"] == 0
    finished = {stage["stage"] for stage in status["stages"] if stage["seconds"] is not None}
    assert {"checks", "report"} <= finished


def test_failed_run_reports_reason(ws):
    """Испорченный kit.json даёт состояние failed и текст ошибки конвейера."""
    broken = ws.out / "broken" / "kit.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{}", encoding="utf-8")

    status = wait_finished(ws, ws.start_audit(str(broken))["job_id"])

    assert status["state"] == "failed"
    assert "не проходит схему Kit" in status["error"]


def test_second_run_rejected_while_first_runs(ws):
    """Одновременно идёт один прогон: второй запуск отклоняется с номером первого."""
    ws.job_launcher = (sys.executable, "-c", "import time; time.sleep(60)")
    first = ws.start_audit(KIT_ERR)

    with pytest.raises(ToolInputError, match=first["job_id"]):
        ws.start_audit(KIT_ERR)


def test_cancelled_run_stops_process(ws):
    """Остановленный прогон получает состояние cancelled, процесс завершается."""
    ws.job_launcher = (sys.executable, "-c", "import time; time.sleep(60)")
    job = ws.start_audit(KIT_ERR)

    ws.cancel_audit(job["job_id"])

    status = ws.audit_status(job["job_id"])
    assert status["state"] == "cancelled"
    assert ws.start_audit(KIT_ERR, label="after_cancel")["job_id"] != job["job_id"]


def test_unknown_job_gives_clear_error(ws):
    """Запрос состояния несуществующего прогона называет его номер."""
    with pytest.raises(ToolInputError, match="20990101-000000-dead"):
        ws.audit_status("20990101-000000-dead")


# --- Чтение результата ---


def test_summary_counts_lists_and_names_documents(ws, run):
    """Сводка считает записи по спискам и проверкам и называет файлы комплекта."""
    summary = ws.report_summary(run)

    assert summary["counts"]["findings"] == 1
    assert summary["counts"]["manual"] == 0
    assert summary["by_check"]["B01_totals"]["findings"] == 1
    assert "invoice.pdf" in {doc["file"] for doc in summary["documents"]}
    assert summary["skipped"] == []


def test_run_found_by_kit_id(ws, run):
    """Прогон можно назвать идентификатором комплекта вместо пути."""
    kit_id = Path(run).name

    assert ws.report_summary(kit_id)["kit_id"] == kit_id
    assert [item["kit_id"] for item in ws.list_runs()["runs"]] == [kit_id]


def test_findings_filtered_by_list(ws, run):
    """Фильтр по списку: в «Проверить вручную» пусто, в «Замечаниях» одна запись по счёту."""
    manual = ws.list_findings(run, bucket="manual")
    findings = ws.list_findings(run, bucket="findings")

    assert manual["total"] == 0
    [row] = findings["findings"]
    assert row["check_id"] == "B01_totals"
    assert (row["file"], row["page"]) == ("invoice.pdf", 1)


def test_unknown_list_name_rejected(ws, run):
    """Неизвестное имя списка отклоняется с подсказкой допустимых значений."""
    with pytest.raises(ToolInputError, match="findings, manual, silent"):
        ws.list_findings(run, bucket="замечания")


def test_finding_sides_carry_file_names_and_quotes(ws, run):
    """У каждой стороны сравнения есть файл, страница и цитата основания."""
    [row] = ws.list_findings(run)["findings"]

    finding = ws.get_finding(run, row["id"])

    first = finding["compared"][0]
    assert (first["file"], first["page"], first["value"]) == ("invoice.pdf", 1, "3 500,00")
    assert "3 500,00" in first["quote"]
    assert finding["images"] == []


def test_unknown_finding_gives_clear_error(ws, run):
    """Неизвестный идентификатор замечания называется в тексте ошибки."""
    with pytest.raises(ToolInputError, match="B01_totals:000000000000"):
        ws.get_finding(run, "B01_totals:000000000000")


def test_page_text_contains_invoice_total(ws, run):
    """Текст первой страницы счёта содержит итог 3 500,00 из фикстуры."""
    page = ws.page_text(run, "invoice.pdf", 1)

    assert "Всего к оплате: 3 500,00" in [line["text"] for line in page["lines"]]


def test_missing_page_rejected(ws, run):
    """Страницы за пределами документа нет: ошибка называет число страниц."""
    with pytest.raises(ToolInputError, match="страниц 1"):
        ws.page_text(run, "invoice.pdf", 5)


# --- Проверки и настройки ---


def test_checks_list_covers_registry_with_modes(ws):
    """Перечень проверок совпадает с реестром, режим берётся из выбранного файла настроек."""
    result = ws.list_checks(RULES_ON)

    checks = {item["id"]: item for item in result["checks"]}
    assert set(checks) == set(REGISTRY)
    assert checks["B01_totals"]["mode"] == "on"
    assert all(item["summary"] for item in checks.values())


def test_rules_copy_changes_only_named_check(ws):
    """Копия настроек меняет только названную проверку, rules/rules.yaml не трогается."""
    original = (ROOT / "rules" / "rules.yaml").read_bytes()

    result = ws.make_rules("g01_findings", {"G01_image_dates": {"bucket": "findings"}})

    copy = load_rules(absolute(result["path"]))
    base = load_rules()
    assert copy.checks["G01_image_dates"].bucket == "findings"
    assert copy.checks["B01_totals"] == base.checks["B01_totals"]
    assert (ROOT / "rules" / "rules.yaml").read_bytes() == original


def test_rules_copy_rejects_unknown_check_and_value(ws):
    """Неизвестная проверка и недопустимый режим отклоняются до записи файла."""
    with pytest.raises(ToolInputError, match="X99_unknown"):
        ws.make_rules("bad", {"X99_unknown": {"mode": "on"}})
    with pytest.raises(ToolInputError, match="off, silent, on"):
        ws.make_rules("bad", {"B01_totals": {"mode": "loud"}})
    assert not (ws.out / "rules" / "bad.yaml").exists()


def test_silent_mode_moves_finding_out_of_lists(ws):
    """B01 в режиме silent: запись уходит в список silent, в отчёте замечаний нет."""
    rules = ws.make_rules("b01_silent", {"B01_totals": {"mode": "silent"}}, base=RULES_ON)

    job = ws.start_audit(KIT_ERR, rules=rules["path"], label="silent")
    status = wait_finished(ws, job["job_id"])

    assert status["summary"]["findings"] == 0
    assert status["summary"]["silent"] == 1
    assert ws.list_findings(status["run"], bucket="silent")["total"] == 1
