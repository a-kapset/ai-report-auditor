from pathlib import Path

from auditor import cli, llm, pipeline
from auditor.models import Report


def run_cli(argv: list[str]) -> int:
    """Код возврата команды, включая выход argparse через SystemExit."""
    try:
        return cli.main(argv)
    except SystemExit as exit_:
        return exit_.code if isinstance(exit_.code, int) else 1


def test_run_by_kit_json_exits_with_code_0(stages, kit_min, kit_min_path, tmp_path):
    """Прогон по kit_json завершается с кодом 0."""
    out_dir = tmp_path / "out"

    code = run_cli(["--kit-json", str(kit_min_path), "--out", str(out_dir)])

    assert code == 0
    assert (out_dir / kit_min.kit_id / "findings.json").is_file()


def test_run_by_folder_exits_with_code_0(stages, kit_dir, tmp_path):
    """Прогон по папке завершается с кодом 0."""
    code = run_cli([str(kit_dir), "--out", str(tmp_path / "out")])

    assert code == 0
    assert len(stages.parsed_paths) == 3


def test_json_flag_prints_findings_json_to_stdout(stages, kit_min, kit_min_path, tmp_path, capsys):
    """Ключ json печатает findings.json в stdout."""
    out_dir = tmp_path / "out"

    code = run_cli(["--kit-json", str(kit_min_path), "--out", str(out_dir), "--json"])

    printed = Report.model_validate_json(capsys.readouterr().out)
    written = Report.model_validate_json(
        (out_dir / kit_min.kit_id / "findings.json").read_text(encoding="utf-8")
    )
    assert code == 0
    assert printed == written


def test_without_json_flag_stdout_is_empty(stages, kit_min_path, tmp_path, capsys):
    """Без ключа json stdout пуст."""
    run_cli(["--kit-json", str(kit_min_path), "--out", str(tmp_path / "out")])

    assert capsys.readouterr().out == ""


def test_rules_flag_reaches_checks(stages, kit_min_path, tmp_path):
    """Ключ rules доходит до проверок."""
    code = run_cli(
        [
            "--kit-json",
            str(kit_min_path),
            "--rules",
            "my_rules.yaml",
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    assert stages.checked_rules.path == Path("my_rules.yaml")


def test_run_error_gives_nonzero_code_and_message(stages, tmp_path, capsys):
    """Ошибка прогона даёт ненулевой код и сообщение."""
    code = run_cli(["--kit-json", str(tmp_path / "missing.json"), "--out", str(tmp_path / "out")])

    assert code != 0
    assert "missing.json" in capsys.readouterr().err


def test_without_folder_and_kit_json_nonzero_code(stages, tmp_path):
    """Без папки и kit_json возвращается ненулевой код."""
    assert run_cli(["--out", str(tmp_path / "out")]) != 0


def test_folder_and_kit_json_together_give_nonzero_code(stages, kit_dir, kit_min_path, tmp_path):
    """Папка и kit_json вместе дают ненулевой код."""
    assert (
        run_cli([str(kit_dir), "--kit-json", str(kit_min_path), "--out", str(tmp_path / "out")])
        != 0
    )


def test_missing_settings_file_gives_code_1_and_message_without_traceback(
    kit_min_path, tmp_path, capsys
):
    """Отсутствие файла настроек даёт код 1 и сообщение без трассировки."""
    code = run_cli(
        ["--kit-json", str(kit_min_path), "--rules", "nope.yaml", "--out", str(tmp_path / "out")]
    )

    err = capsys.readouterr().err
    assert code == 1
    assert "nope.yaml" in err
    assert "Traceback" not in err


def test_model_error_gives_code_1_and_message_without_traceback(
    kit_min_path, tmp_path, capsys, monkeypatch
):
    """Ошибка сервера модели даёт код 1 и сообщение без трассировки."""

    def fail(*args, **kwargs):
        raise llm.LLMError("Сервер модели не принял ключ LLM_API_KEY")

    monkeypatch.setattr(pipeline, "run", fail)

    code = run_cli(["--kit-json", str(kit_min_path), "--out", str(tmp_path / "out")])

    err = capsys.readouterr().err
    assert code == 1
    assert "LLM_API_KEY" in err
    assert "Traceback" not in err
