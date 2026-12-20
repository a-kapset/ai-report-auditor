"""Очистка шума текстового слоя до извлечения (раздел 4 `docs/architecture.md`).

Убираются штампы электронной подписи, колонтитулы и символы нулевой ширины,
«No» перед номером заменяется на «№». Даты штампов не сохраняются: в контракте
разобранного документа для них нет поля, а проверкам они не нужны. Свои даты
штампов легко принять за дату документа, поэтому штамп убирается целиком.

Распознаются два вида штампов из документов заказчика: штамп
«ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ» с блоками «ОТПРАВЛЕНО», «ПОДПИСАН»,
«Сертификат» и временем «(MSK)», и таблица оператора «Документ подписан
и передан через оператора ЭДО» с графами «Организация, сотрудник»,
«Сертификат:», «Дата и время подписания».
"""

import math
import re
from collections import defaultdict
from collections.abc import Sequence

from auditor.ingest import params
from auditor.models import Line, Page

_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))
"""Символы нулевой ширины, знак порядка байтов и мягкий перенос."""

_STAMP_CONTAINS = re.compile(
    r"ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ"
    r"|Документ подписан и передан через"
    r"|Подпись соответствует файлу документа"
    r"|\d{2}\.\d{2}\.\d{2,4}\s+\d{1,2}:\d{2}\s*\(MSK\)"
)
"""Фразы, которые встречаются только в штампах подписи. Время «(MSK)» считается
признаком штампа только сразу после даты и времени, как в штампе: «в 10:00 (MSK)»
в тексте отчёта штампом не считается. Короткий блок текста с «12.03.2025 10:00 (MSK)»
подряд будет убран как штамп; в отчётах заказчика такой записи нет."""

_PAGE_NUMBER = re.compile(r"(\d{1,4})(/\d{1,4})?")
"""Номер страницы в колонтитуле: «8» или «2/4»."""

_PAGE_WORDS = frozenset({"стр", "стр.", "страница", "лист", "page"})
"""Слова, после которых стоит номер страницы."""

_DASHES = frozenset({"-", "–", "—"})
"""Тире вокруг номера страницы: «- 3 -»."""


def _is_page_number(tokens: list[str], index: int) -> bool:
    """Решает, может ли число на месте `index` быть номером страницы.

    Да, если в строке кроме него только тире, если перед ним слово «стр»,
    «страница», «лист», если после него «из», или если оно первое в строке
    («8 Конфиденциально»). Число после «№» номером страницы не бывает.
    """
    previous = tokens[index - 1] if index > 0 else ""
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if previous == "№":
        return False
    alone = all(token in _DASHES for i, token in enumerate(tokens) if i != index)
    return alone or index == 0 or previous in _PAGE_WORDS or following in ("из", "of")


_STAMP_START = re.compile(
    r"^(?:(?:ОТПРАВЛЕНО|ПОДПИСАН|ПОЛУЧЕНО)\b"
    r"|Сертификат(?::|\s+[0-9A-Fa-f]{16,})"
    r"|Оператор ЭДО\b"
    r"|Идентификатор(?: документа|:)"
    r"|Организация, сотрудник"
    r"|Дата и время подписания)"
)
"""Начало первой строки блока штампа. Регистр важен: в тексте договоров эти слова строчные."""

_NUMERO_GLUED = re.compile(r"No\.?(\d\S*)")


def clean_text(text: str) -> str:
    """Убирает из текста символы нулевой ширины, знак порядка байтов и мягкий перенос.

    Args:
        text: Текст слова из текстового слоя.

    Returns:
        Текст без невидимых символов; может стать пустым.
    """
    return text.translate(_INVISIBLE)


def is_stamp_block(lines: Sequence[str]) -> bool:
    """Решает, относится ли текстовый блок PDF к штампу электронной подписи.

    Блок считается штампом, если в нём не больше `params.STAMP_MAX_LINES`
    строк и либо в нём есть фраза из штампа (`_STAMP_CONTAINS`), либо его первая строка начинается
    со служебного слова штампа. Ограничение по строкам защищает абзацы
    договора, где те же слова встречаются в тексте.

    Args:
        lines: Строки блока в порядке текстового слоя.

    Returns:
        `True`, если блок нужно убрать.
    """
    if not lines or len(lines) > params.STAMP_MAX_LINES:
        return False
    if _STAMP_CONTAINS.search(" ".join(lines)):
        return True
    return bool(_STAMP_START.match(lines[0].strip()))


def is_stamp_line(line: str) -> bool:
    """Решает, относится ли строка PDF внутри длинного блока к штампу подписи.

    Штамп иногда попадает в один текстовый блок с таблицей, которую он
    перекрывает. Тогда убирается только строка с фразой, которая встречается
    лишь в штампах; служебное слово в начале строки здесь не признак.

    Args:
        line: Текст строки PDF.

    Returns:
        `True`, если строку нужно убрать.
    """
    return bool(_STAMP_CONTAINS.search(line))


def fix_numero(line: Line) -> None:
    """Заменяет «No» и «No.» перед номером на «№» в словах и тексте строки.

    Отдельное слово «No» меняется, если следующее слово начинается с цифры;
    слитное «No123» становится «№123». Строка меняется на месте.

    Args:
        line: Строка с каналом `text`; `line.text` пересобирается из слов.
    """
    changed = False
    for index, word in enumerate(line.words):
        following = line.words[index + 1].text if index + 1 < len(line.words) else ""
        if word.text in ("No", "No.") and following[:1].isdigit():
            word.text = "№"
            changed = True
        elif glued := _NUMERO_GLUED.fullmatch(word.text):
            word.text = "№" + glued.group(1)
            changed = True
    if changed:
        line.text = " ".join(word.text for word in line.words)


def _head_key(text: str, page_number: int) -> str:
    """Вид строки колонтитула: без регистра, номер страницы заменён сдвигом.

    Номером страницы считается первое отдельное число до четырёх цифр или
    числитель дроби вида «2/4», стоящее там, где бывает номер страницы
    (`_is_page_number`). Он заменяется на сдвиг относительно номера
    страницы в PDF: «Стр. 8» на странице 1 и «Стр. 9» на странице 2 дают
    один вид, а «№ 17» и «№ 27» на соседних страницах разные. Остальные
    числа, даты и знаменатель дроби сравниваются как есть. Число, которое
    растёт ровно на единицу от страницы к странице («1 декабря» на первой,
    «2 декабря» на второй), от номера страницы не отличить.
    """
    tokens = text.casefold().split()
    for index, token in enumerate(tokens):
        number = _PAGE_NUMBER.fullmatch(token)
        if number and _is_page_number(tokens, index):
            tokens[index] = f"#{int(number.group(1)) - page_number}{number.group(2) or ''}"
            break
    return " ".join(tokens)


def drop_running_heads(pages: Sequence[Page]) -> None:
    """Убирает колонтитулы: строки, повторяющиеся у края многих страниц.

    Строка у края лежит в верхней или нижней полосе высотой
    `params.HEAD_ZONE_SHARE` от высоты страницы. Она считается колонтитулом,
    если строка того же вида (отличаться может только номер страницы,
    см. `_head_key`) стоит у края не меньше чем на `params.HEAD_MIN_PAGES` страницах и не меньше чем
    на доле `params.HEAD_PAGE_SHARE` страниц документа. У документов
    короче `params.HEAD_MIN_PAGES` страниц колонтитулы не ищутся.
    Строки удаляются из `Page.lines` на месте.

    Args:
        pages: Все страницы документа.
    """
    if len(pages) < params.HEAD_MIN_PAGES:
        return

    def at_edge(line: Line, page: Page) -> bool:
        zone = params.HEAD_ZONE_SHARE * page.height
        return line.bbox.y1 <= zone or line.bbox.y0 >= page.height - zone

    seen: dict[str, set[int]] = defaultdict(set)
    for page in pages:
        for line in page.lines:
            if at_edge(line, page):
                seen[_head_key(line.text, page.number)].add(page.number)
    needed = max(params.HEAD_MIN_PAGES, math.ceil(params.HEAD_PAGE_SHARE * len(pages)))
    heads = {key for key, numbers in seen.items() if len(numbers) >= needed}
    if not heads:
        return
    for page in pages:
        page.lines = [
            line
            for line in page.lines
            if not (at_edge(line, page) and _head_key(line.text, page.number) in heads)
        ]
