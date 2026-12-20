from datetime import time
from itertools import product

import pytest

from auditor.normalize import parse_time


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("00:00", time.min), ("23:59", time(23, 59)), ("7:05", time(7, 5)), (" 07:05 ", time(7, 5))],
)
def test_parses_time_to_minute_precision(raw: str, expected: time) -> None:
    """Время разбирается с точностью до минут."""
    assert parse_time(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["12:200", "24:00", "23:60", "12:2", "012:20", "12:20:00", "12:20 UTC", "12 : 20", "", "  "],
)
def test_returns_error_flag_for_invalid_time(raw: str) -> None:
    """Для некорректного времени возвращается признак ошибки."""
    assert parse_time(raw) is None


def test_time_parsing_recovers_every_minute_of_day() -> None:
    """Разбор времени восстанавливает каждую минуту суток."""
    for hour, minute in product(range(24), range(60)):
        expected = time(hour, minute)
        assert parse_time(expected.strftime("%H:%M")) == expected
        assert parse_time(f"{hour}:{minute:02d}") == expected
