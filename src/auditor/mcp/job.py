"""Процесс одного прогона для MCP-сервера: конвейер и запись хода в файл событий.

Сервер запускает модуль отдельным процессом (`python -m auditor.mcp.job`),
чтобы вывод распознавания и SDK модели не попал в канал протокола. Каждая
строка файла событий содержит JSON: начало и конец стадии, итог прогона
или текст ошибки. Сервер читает файл и отвечает агенту, как идёт прогон.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from auditor import llm, pipeline
from auditor.ui.runner import StageEvent, run_audit


def build_parser() -> argparse.ArgumentParser:
    """Описывает аргументы процесса прогона.

    Returns:
        Разборщик аргументов: источник комплекта, каталог вывода, настройки и файл событий.
    """
    parser = argparse.ArgumentParser(prog="python -m auditor.mcp.job")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--kit", type=Path, help="папка комплекта с PDF")
    source.add_argument("--kit-json", type=Path, help="готовый kit.json")
    parser.add_argument("--out", type=Path, required=True, help="каталог вывода")
    parser.add_argument("--rules", type=Path, help="файл настроек вместо rules/rules.yaml")
    parser.add_argument("--events", type=Path, required=True, help="файл событий JSON Lines")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Запускает конвейер и пишет события прогона.

    Args:
        argv: Аргументы без имени модуля; `None` означает `sys.argv[1:]`.

    Returns:
        0 после успешного прогона, 1 после ошибки конвейера или сервера модели.
    """
    args = build_parser().parse_args(argv)
    args.events.parent.mkdir(parents=True, exist_ok=True)

    def write(event: dict[str, Any]) -> None:
        """Дописывает событие в файл и сразу сбрасывает его на диск."""
        with args.events.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    def on_stage(event: StageEvent) -> None:
        """Записывает начало или конец стадии конвейера."""
        write(
            {"event": "stage", "stage": event.stage, "kind": event.kind, "seconds": event.seconds}
        )

    try:
        report = run_audit(
            kit_dir=args.kit,
            kit_json=args.kit_json,
            out_dir=args.out,
            rules_path=args.rules,
            on_stage=on_stage,
        )
    except (pipeline.PipelineError, llm.LLMError) as error:
        write({"event": "error", "message": str(error)})
        print(f"auditor.mcp.job: ошибка: {error}", file=sys.stderr)
        return 1
    lists = [finding.bucket for finding in report.findings]
    write(
        {
            "event": "done",
            "kit_id": report.kit_id,
            "findings": lists.count("findings"),
            "manual": len(lists) - lists.count("findings"),
            "silent": len(report.silent),
            "skipped": len(report.skipped),
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
