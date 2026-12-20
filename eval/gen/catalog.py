"""Каталог комплектов, которые собирает генератор.

Ключ каталога служит именем папки в `data/synthetic/` и значением поля `kit`
в эталоне. Чистый мини-комплект лежит под своим именем, комплекты с ошибками
получаются из него правками из `edits.py`.
"""

from collections.abc import Callable

from eval.gen.edits import EDITS
from eval.gen.kits import mini_clean
from eval.gen.spec import KitSpec


def _edited(name: str, edit: Callable[[KitSpec, str], KitSpec]) -> Callable[[], KitSpec]:
    """Готовит функцию, которая описывает комплект с одной правкой.

    Args:
        name: Имя комплекта с ошибкой.
        edit: Правка из `EDITS`.

    Returns:
        Функция без аргументов, которая применяет правку к чистому комплекту.
    """

    def make() -> KitSpec:
        return edit(mini_clean(), name)

    return make


KITS: dict[str, Callable[[], KitSpec]] = {
    "mini_clean": mini_clean,
    **{name: _edited(name, edit) for name, edit in EDITS.items()},
}
"""Все комплекты по имени."""
