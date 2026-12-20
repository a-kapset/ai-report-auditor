"""Команда генератора: `uv run python -m eval.gen --out data/synthetic`.

Каждый комплект собирается в свою папку `<out>/<имя комплекта>/`.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from eval.gen.build import build_kit
from eval.gen.catalog import KITS


def main(argv: Sequence[str] | None = None) -> int:
    """Собирает выбранные комплекты.

    Args:
        argv: Аргументы без имени команды; `None` означает `sys.argv[1:]`.

    Returns:
        0 после сборки. Неизвестное имя комплекта завершает процесс
        через argparse с кодом 2.
    """
    parser = argparse.ArgumentParser(
        prog="python -m eval.gen",
        description="Собирает синтетические комплекты документов в PDF.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data/synthetic"),
        help="каталог, в котором создаются папки комплектов; по умолчанию data/synthetic",
    )
    parser.add_argument(
        "--kit",
        action="append",
        choices=sorted(KITS),
        help="имя комплекта; можно повторить; по умолчанию все",
    )
    args = parser.parse_args(argv)
    for name in args.kit or sorted(KITS):
        kit_dir = args.out / name
        build_kit(KITS[name](), kit_dir)
        print(f"{name}: {kit_dir}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
