"""Запуск оболочки: `uv run python -m auditor.ui [ключи streamlit]`.

Сбор статистики Streamlit выключен ключом `--browser.gatherUsageStats=false`.
Остальные ключи передаются в `streamlit run` как есть, например
`--server.port=8501` или `--server.address=0.0.0.0` в Docker.
"""

import sys
from collections.abc import Sequence
from pathlib import Path

APP = Path(__file__).with_name("app.py")
"""Скрипт страницы."""


def streamlit_args(extra: Sequence[str]) -> list[str]:
    """Собирает аргументы `streamlit run` для оболочки.

    Args:
        extra: Дополнительные ключи из командной строки.

    Returns:
        Аргументы: команда, скрипт, выключенная телеметрия и дополнительные ключи.
    """
    return ["run", str(APP), "--browser.gatherUsageStats=false", *extra]


def main(argv: Sequence[str] | None = None) -> None:
    """Запускает сервер Streamlit с оболочкой.

    Args:
        argv: Ключи для `streamlit run`; `None` означает `sys.argv[1:]`.
    """
    from streamlit.web import cli

    cli.main(args=streamlit_args(sys.argv[1:] if argv is None else argv), prog_name="streamlit")


if __name__ == "__main__":
    main()
