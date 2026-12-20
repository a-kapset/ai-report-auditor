"""Пишет общие фикстуры `kit_min.json` и `kit_err.json` из конструкторов `tests/factories.py`.

Запуск из корня репозитория: `uv run python -m tests.fixtures.make_kits`.
Тест `tests/models` сверяет файлы в git с тем, что пишет скрипт: после правки
конструкторов фикстуры нужно пересобрать.
"""

from decimal import Decimal
from pathlib import Path

from tests.factories import make_kit

HERE = Path(__file__).parent


def build() -> dict[str, str]:
    """Собирает тексты фикстур.

    Returns:
        JSON по имени файла: `kit_min.json` с согласованным комплектом
        и `kit_err.json`, где итог счёта 3 500,00 при итоге акта 3 000,00.
    """
    return {
        "kit_min.json": make_kit().model_dump_json(indent=2) + "\n",
        "kit_err.json": make_kit(invoice_total=Decimal("3500.00")).model_dump_json(indent=2) + "\n",
    }


def main() -> None:
    """Записывает фикстуры рядом со скриптом."""
    for name, text in build().items():
        (HERE / name).write_text(text, encoding="utf-8", newline="\n")
        print(HERE / name)


if __name__ == "__main__":
    main()
