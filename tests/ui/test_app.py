from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from auditor.ui.__main__ import streamlit_args

APP = Path(__file__).parents[2] / "src" / "auditor" / "ui" / "app.py"
FIXTURES = Path(__file__).parents[1] / "fixtures"


@pytest.fixture
def app(tmp_path, monkeypatch) -> AppTest:
    monkeypatch.setenv("AUDITOR_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    test = AppTest.from_file(str(APP), default_timeout=60)
    test.run()
    return test


def run_with_kit_json(app: AppTest, kit_json: Path, rules: Path | None = None) -> AppTest:
    app.text_input(key="kit_json").input(str(kit_json))
    if rules is not None:
        app.text_input(key="rules").input(str(rules))
    app.button(key="run").click()
    return app.run()


def metrics(app: AppTest) -> dict[str, str]:
    return {metric.label: metric.value for metric in app.metric}


def test_page_opens_without_errors(app):
    """Страница открывается без ошибок."""
    assert not app.exception
    assert "аудитор" in app.title[0].value.lower()


def test_without_kit_button_asks_to_upload_documents(app):
    """Без комплекта кнопка просит загрузить документы."""
    app.button(key="run").click()
    app.run()

    assert not app.exception
    assert any("загрузите" in warning.value.lower() for warning in app.warning)


def test_run_shows_totals_and_opens_finding(app):
    """Прогон показывает итоги и открывает замечание."""
    run_with_kit_json(app, FIXTURES / "kit_err.json", FIXTURES / "rules_on.yaml")

    assert not app.exception
    assert metrics(app)["Замечаний"] == "1"
    assert metrics(app)["Проверить вручную"] == "0"
    # Замечание раскрывается: в нём сравниваемые значения.
    [finding] = [item for item in app.expander if "Итог" in item.label or "сумм" in item.label]
    assert any("3 500,00" in str(table.value.to_dict()) for table in finding.table)


def test_after_run_report_file_links_exist(app, tmp_path):
    """После прогона есть ссылки на файлы отчёта."""
    run_with_kit_json(app, FIXTURES / "kit_min.json")

    labels = [button.label for button in app.get("download_button")]
    assert any("report.html" in label for label in labels)
    assert any(str(tmp_path / "out") in item.value for item in app.code)


def test_run_error_shown_clearly(app, tmp_path):
    """Ошибка прогона показана понятно."""
    run_with_kit_json(app, tmp_path / "missing.json")

    assert not app.exception
    assert any("missing.json" in error.value for error in app.error)


def test_server_folder_run_error_shown_as_one_line(app, tmp_path):
    # Пока нет стадий 4.x, конвейер называет недостающую стадию; потом папку без PDF.
    """Ошибка прогона по папке на сервере показана одной строкой."""
    empty = tmp_path / "empty"
    empty.mkdir()
    app.text_input(key="server_dir").input(str(empty))
    app.button(key="run").click()
    app.run()

    assert not app.exception
    assert len(app.error) == 1
    assert "Traceback" not in app.error[0].value


def test_ui_starts_without_telemetry():
    """Интерфейс запускается без телеметрии."""
    args = streamlit_args(["--server.port=9000"])

    assert args[:2] == ["run", str(APP)]
    assert "--browser.gatherUsageStats=false" in args
    assert args[-1] == "--server.port=9000"
