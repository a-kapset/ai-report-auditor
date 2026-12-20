"""Разбор времени с точностью до минут."""

import re
from datetime import time

_TIME = re.compile(r"(?P<hour>[0-9]{1,2}):(?P<minute>[0-9]{2})")


def parse_time(raw: str) -> time | None:
    """Разбирает время в формате `H:MM` или `HH:MM`.

    Args:
        raw: Фрагмент с временем так, как оно записано в документе.

    Returns:
        Время или `None`, если запись пуста или время невозможно. Например,
        `12:200` даёт `None` и сохраняется у вызывающего кода в исходном виде.
    """
    match = _TIME.fullmatch(raw.strip())
    if match is None:
        return None
    try:
        return time(int(match["hour"]), int(match["minute"]))
    except ValueError:
        return None
