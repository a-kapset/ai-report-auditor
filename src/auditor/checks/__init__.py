"""Стадия 5: проверки комплекта.

`run(kit, rules)` запускает зарегистрированные проверки и возвращает
`CheckResult`: замечания, записи режима silent и пропуски. Каждая проверка
лежит в своём модуле этого пакета и регистрируется декоратором `@check`.
Пакет импортирует свои модули при импорте, поэтому отдельного списка
проверок нет.
"""

import importlib
import pkgutil

from auditor.checks.registry import CheckResult, check, run


def _discover() -> None:
    """Импортирует все модули пакета, чтобы их проверки попали в реестр."""
    for module in pkgutil.iter_modules(__path__):
        if module.name != "registry":
            importlib.import_module(f"{__name__}.{module.name}")


_discover()

__all__ = ["CheckResult", "check", "run"]
