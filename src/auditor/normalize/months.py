"""Разбор названий месяцев по русским падежным формам."""

_MONTH_FORMS = (
    ("январь", "января", "январю", "январем", "январе"),
    ("февраль", "февраля", "февралю", "февралем", "феврале"),
    ("март", "марта", "марту", "мартом", "марте"),
    ("апрель", "апреля", "апрелю", "апрелем", "апреле"),
    ("май", "мая", "маю", "маем", "мае"),
    ("июнь", "июня", "июню", "июнем", "июне"),
    ("июль", "июля", "июлю", "июлем", "июле"),
    ("август", "августа", "августу", "августом", "августе"),
    ("сентябрь", "сентября", "сентябрю", "сентябрем", "сентябре"),
    ("октябрь", "октября", "октябрю", "октябрем", "октябре"),
    ("ноябрь", "ноября", "ноябрю", "ноябрем", "ноябре"),
    ("декабрь", "декабря", "декабрю", "декабрем", "декабре"),
)
_MONTH_BY_FORM = {form: month for month, forms in enumerate(_MONTH_FORMS, 1) for form in forms}


def _differs_by_one_letter(left: str, right: str) -> bool:
    """Проверяет, сводится ли разница к одной замене, вставке или удалению буквы.

    Args:
        left: Слово из документа, состоящее из букв.
        right: Падежная форма месяца.

    Returns:
        `True`, если слова различаются ровно одной такой правкой.
    """
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right, strict=True)) == 1
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    return len(longer) == len(shorter) + 1 and any(
        shorter == longer[:index] + longer[index + 1 :] for index in range(len(longer))
    )


def parse_month(raw: str) -> int:
    """Возвращает номер месяца по одному русскому слову в любом падеже.

    Учитывает варианты с «е» и «ё». Точная форма имеет приоритет. Одна
    вставка, замена или удаление буквы допустимы, если подходит один месяц.
    Вызывающий код передаёт только слово из позиции, где ожидается название
    месяца. Обычные слова могут совпасть с опечаткой. Например, «чай»
    разбирается как «май».

    Args:
        raw: Кандидат на название месяца без дня, года и предлога.

    Returns:
        Номер месяца от 1 до 12.

    Raises:
        ValueError: Название не распознано или подходят несколько месяцев.
    """
    word = raw.strip().lower().replace("ё", "е")
    if not word.isalpha():
        raise ValueError("Нужно одно название месяца")

    exact_month = _MONTH_BY_FORM.get(word)
    if exact_month is not None:
        return exact_month

    candidates = {
        month for form, month in _MONTH_BY_FORM.items() if _differs_by_one_letter(word, form)
    }
    if len(candidates) != 1:
        raise ValueError("Не удалось однозначно определить месяц")
    return candidates.pop()
