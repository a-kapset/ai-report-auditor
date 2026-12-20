"""Строки страницы для правил классификации: нормализация и верхняя зона."""

import re

from auditor.models import Line, Page

_SPACES = re.compile(r"\s+")


def norm(text: str) -> str:
    """Готовит текст к сравнению с правилами.

    Приводит к нижнему регистру, заменяет «ё» на «е», «No» перед числом на «№»
    и схлопывает пробелы. Регулярные выражения правил пишутся под этот вид.

    Args:
        text: Строка документа.

    Returns:
        Нормализованная строка.
    """
    text = text.casefold().replace("ё", "е")
    text = re.sub(r"\bno\.?\s*(?=\d)", "№ ", text)
    return _SPACES.sub(" ", text).strip()


def top_lines(page: Page, zone: float, limit: int | None = None) -> list[Line]:
    """Строки страницы, верх которых лежит в верхней доле `zone` высоты страницы.

    Строки идут сверху вниз; каналы `text` и `ocr` не различаются.

    Args:
        page: Страница.
        zone: Доля высоты страницы, от 0 до 1.
        limit: Сколько строк взять самое большее; `None` означает все.

    Returns:
        Строки верхней зоны в порядке чтения.
    """
    bottom = page.height * zone
    lines = sorted(
        (line for line in page.lines if line.bbox.y0 < bottom),
        key=lambda line: (line.bbox.y0, line.bbox.x0),
    )
    return lines[:limit] if limit is not None else lines


def first_match[K](lines: list[Line], rules: list[tuple[K, re.Pattern[str]]]) -> K | None:
    """Вид по самой верхней строке, которая подходит под одно из правил.

    Для каждой строки правила проверяются по порядку списка, поэтому более
    узкое правило ставится раньше общего («счет-оферта» раньше «счет»).

    Args:
        lines: Строки в порядке чтения.
        rules: Пары (вид, выражение) для нормализованной строки.

    Returns:
        Вид первого совпадения или `None`, если ни одна строка не подошла.
    """
    for line in lines:
        text = norm(line.text)
        for kind, pattern in rules:
            if pattern.search(text):
                return kind
    return None
