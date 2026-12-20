"""Статистика оценки: доверительный интервал Уилсона и разброс по прогонам."""

import math
from collections.abc import Sequence

Z = 1.96
"""Квантиль нормального распределения для 95 % интервала."""


def wilson(successes: int, total: int, z: float = Z) -> tuple[float, float] | None:
    """Считает доверительный интервал Уилсона для доли.

    Эталон мал, поэтому доля приводится с интервалом (раздел 8 архитектуры):
    36 найденных из 45 дают примерно 66–89 %.

    Args:
        successes: Число успехов.
        total: Число наблюдений.
        z: Квантиль нормального распределения.

    Returns:
        Нижняя и верхняя граница доли; `None`, если наблюдений нет.
    """
    if total == 0:
        return None
    share = successes / total
    denominator = 1 + z * z / total
    center = (share + z * z / (2 * total)) / denominator
    half = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total)) / denominator
    return (max(0.0, center - half), min(1.0, center + half))


def spread(values: Sequence[float]) -> tuple[float, float, float]:
    """Возвращает минимум, медиану и максимум значений по прогонам.

    Args:
        values: Значения метрики, по одному на прогон; не пусто.

    Returns:
        Минимум, медиана, максимум.
    """
    ordered = sorted(values)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return ordered[0], median, ordered[-1]
