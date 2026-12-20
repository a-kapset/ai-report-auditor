"""Команда `audit`: прогон конвейера из командной строки.

Запуск: `uv run audit <папка комплекта> --out out/` или
`uv run audit --kit-json <kit.json> --out out/`. Сводка прогона и ошибки
печатаются в stderr, поэтому с ключом `--json` в stdout идёт только JSON отчёта.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from auditor import llm, pipeline


def build_parser() -> argparse.ArgumentParser:
    """Описывает аргументы команды `audit`.

    Returns:
        Разборщик аргументов. Папка комплекта необязательна: её заменяет `--kit-json`.
    """
    parser = argparse.ArgumentParser(
        prog="audit",
        description="Проверяет отчётный комплект и пишет замечания в <out>/<kit_id>/.",
    )
    parser.add_argument("kit_dir", nargs="?", type=Path, help="папка комплекта с PDF")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("out"),
        help="каталог вывода, по умолчанию out",
    )
    parser.add_argument(
        "--kit-json",
        type=Path,
        help="готовый kit.json со связями: запускаются только проверки и отчёт",
    )
    parser.add_argument("--rules", type=Path, help="файл настроек вместо rules/rules.yaml")
    parser.add_argument(
        "--json",
        action="store_true",
        help="напечатать findings.json в стандартный вывод",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Разбирает аргументы, запускает конвейер и печатает итог.

    Args:
        argv: Аргументы без имени команды; `None` означает `sys.argv[1:]`.

    Returns:
        0 при успешном прогоне, 1 при ошибке прогона или сервера модели
        (например, без ключа `LLM_API_KEY`). Неверные аргументы
        завершают процесс через argparse с кодом 2.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if (args.kit_dir is None) == (args.kit_json is None):
        parser.error("укажите папку комплекта или ключ --kit-json, но не оба сразу")

    try:
        report = pipeline.run(
            args.kit_dir,
            args.out,
            rules_path=args.rules,
            kit_json=args.kit_json,
        )
    except (pipeline.PipelineError, llm.LLMError) as error:
        print(f"audit: ошибка: {error}", file=sys.stderr)
        return 1

    kit_out = args.out / report.kit_id
    if args.json:
        sys.stdout.write((kit_out / "findings.json").read_text(encoding="utf-8"))
    manual = sum(1 for finding in report.findings if finding.bucket == "manual")
    print(
        f"Готово: {kit_out}. Замечаний: {len(report.findings) - manual}, "
        f"проверить вручную: {manual}, пропущено проверок: {len(report.skipped)}.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
