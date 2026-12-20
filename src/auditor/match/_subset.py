"""Поиск единственного состава сводной строки среди отобранных позиций."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException, Inexact, localcontext
from typing import Literal

_MAX_DIGITS = 4096
"""Ограничение памяти на разрядность одной суммы при аномальных порядках."""


@dataclass(frozen=True, slots=True)
class SubsetResult:
    """Итог поиска. Только доказанное единственное решение содержит ID."""

    status: Literal["unique", "no_match", "ambiguous", "incomplete", "limit"]
    ids: tuple[str, ...] = ()


def find_subset(
    target: Decimal | None,
    candidates: Sequence[tuple[str, Decimal | None]],
    *,
    max_states: int,
) -> SubsetResult:
    """Ищет группы из двух и более разных позиций с заданной суммой.

    Args:
        target: Подтверждённая сумма строки документа.
        candidates: Отобранные вызывающим кодом пары ID и суммы позиции.
            Отсутствующее значение передаётся как None.
        max_states: Лимит числа хранимых состояний с учётом пустой группы.

    Returns:
        unique содержит отсортированные ID. no_match и ambiguous означают
        отсутствие группы и несколько групп соответственно. При неполных
        данных (incomplete) или исчерпании лимита (limit) вывод невозможен.
        Одиночные совпадения обрабатывает вызывающий код.
    """
    if target is None or not target.is_finite():
        return SubsetResult("incomplete")
    items: dict[str, Decimal] = {}
    for key, amount in candidates:
        if not key.strip() or key in items or amount is None or not amount.is_finite():
            return SubsetResult("incomplete")
        items[key] = amount
    if len(items) < 2:
        return SubsetResult("no_match")
    if max_states < 1:
        return SubsetResult("limit")

    # Для точного сложения нужны все разряды от младшего до старшего
    # и запас для переноса при суммировании нескольких слагаемых.
    high = max(v.adjusted() for v in items.values())
    low = min(v.adjusted() - len(v.as_tuple().digits) + 1 for v in items.values())
    precision = high - low + 1 + len(str(len(items)))
    if precision > _MAX_DIGITS:
        return SubsetResult("limit")
    with localcontext() as ctx:
        ctx.prec = precision
        ctx.traps[Inexact] = True
        try:
            return _search(target, items, max_states)
        except DecimalException:
            return SubsetResult("incomplete")


def _search(target: Decimal, items: dict[str, Decimal], max_states: int) -> SubsetResult:
    """Хранит один состав на состояние, а при нескольких составах ставит None."""
    # Размер 2 объединяет все группы из двух и более позиций.
    states: dict[tuple[Decimal, int], tuple[str, ...] | None] = {(Decimal(0), 0): ()}
    goal = (target, 2)
    nonnegative = all(v >= 0 for v in items.values())
    for key, amount in sorted(items.items()):
        # Снимок не даёт повторно включить ту же позицию.
        for (total, size), path in states.copy().items():
            new_total = total + amount
            if nonnegative and new_total > target:
                continue
            state = (new_total, min(size + 1, 2))
            if state in states:
                states[state] = None
            elif len(states) >= max_states:
                return SubsetResult("limit")
            else:
                states[state] = None if path is None else (*path, key)
            if state == goal and states[state] is None:
                return SubsetResult("ambiguous")

    if goal not in states:
        return SubsetResult("no_match")
    ids = states[goal]
    if ids is None:
        return SubsetResult("ambiguous")
    return SubsetResult("unique", ids)
