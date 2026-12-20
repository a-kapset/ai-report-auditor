"""G02: невозможные дата и время на изображениях («12:200», «31.02.2026»)."""

import calendar
import re

from auditor.checks.image_stamps import stamp_finding
from auditor.checks.registry import check
from auditor.config import RuleParams
from auditor.models import Finding, Kit, Stamp

_CHECK_ID = "G02_impossible_stamps"

_TIME = re.compile(r"(?P<h>\d{1,2})[:.](?P<m>\d{2,})(?:[:.](?P<s>\d{2,}))?")
_DATE = re.compile(r"(?P<d>\d{1,2})[./](?P<m>\d{1,2})(?:[./](?P<y>\d{2}|\d{4}))?")


@check(id=_CHECK_ID, type="G", needs=["figures"])
def impossible_stamps(kit: Kit, params: RuleParams) -> list[Finding]:
    """Ищет на изображениях время и даты, которых не бывает.

    Неразобранный штамп (`parse_ok = False`) ещё не ошибка: у даты без года
    значения нет, если год не удалось определить. Поэтому невозможность
    проверяется по записи `raw`. Периоды G02 не смотрит.

    Args:
        kit: Комплект с изображениями.
        params: `disagreement_confidence` задаёт уверенность записи по
            несогласованному штампу.

    Returns:
        По записи на каждый невозможный штамп.
    """
    findings = []
    for figure in kit.figures:
        for stamp in figure.stamps:
            if not is_impossible(stamp):
                continue
            noun = "время" if stamp.kind == "time" else "дата"
            adjective = "Невозможное" if stamp.kind == "time" else "Невозможная"
            message = f"{adjective} {noun} «{stamp.raw}» на изображении."
            findings.append(stamp_finding(_CHECK_ID, figure, stamp, message, params))
    return findings


def is_impossible(stamp: Stamp) -> bool:
    """Решает, что запись даты или времени невозможна.

    Время невозможно, если часов больше 23, минут или секунд больше 59. Дата
    невозможна, если месяц вне 1–12, день меньше 1 или больше числа дней месяца;
    без года допустимо 29 февраля. Запись другого вида не признаётся
    невозможной: правило молчит, а не гадает. Запись даты без года, которая
    читается как допустимое время («09.15»), тоже не признаётся: модель могла
    назвать датой время съёмки через точку.

    Args:
        stamp: Штамп изображения.

    Returns:
        `True`, если штамп не разобран и его запись не может быть датой или временем.
    """
    if stamp.parse_ok or stamp.kind == "period":
        return False
    raw = stamp.raw.strip()
    if stamp.kind == "time":
        return _time_impossible(raw) is True
    match = _DATE.fullmatch(raw)
    if match is None:
        return False
    if match["y"] is None and _time_impossible(raw) is False:
        return False
    day, month = int(match["d"]), int(match["m"])
    if not 1 <= month <= 12 or day < 1:
        return True
    year = match["y"]
    if year is None:
        return day > calendar.monthrange(2024, month)[1]  # високосный год: 29 февраля допустимо
    full_year = int(year) + 2000 if len(year) == 2 else int(year)
    return day > calendar.monthrange(full_year, month)[1]


def _time_impossible(raw: str) -> bool | None:
    """Решает, невозможна ли запись как время.

    Args:
        raw: Запись без пробелов по краям.

    Returns:
        `True`, если часов больше 23, минут или секунд больше 59; `False`, если
        время допустимо; `None`, если запись не похожа на время.
    """
    match = _TIME.fullmatch(raw)
    if match is None:
        return None
    return int(match["h"]) > 23 or int(match["m"]) > 59 or int(match["s"] or 0) > 59
