"""Разбор денежных сумм и кодов валют из одного фрагмента документа."""

import re
from decimal import Decimal

_AMOUNT = re.compile(
    r"(?:(?P<currency>[A-Za-z]{3}) +)?(?P<sign>-?)(?P<whole>[0-9][0-9 .,]*?)"
    r"(?:(?P<separator>[.,-])(?P<fraction>[0-9]{2}))?"
    r"(?: +(?P<suffix>[A-Za-z]{3}|[Рр][Уу][Бб]\.?|₽))?"
)
_GROUPED_WHOLE = re.compile(r"[0-9]{1,3}(?P<group>[ ,.])[0-9]{3}(?:(?P=group)[0-9]{3})*")
_SPACE_TRANSLATION = str.maketrans({"\u00a0": " ", "\u202f": " "})
_CURRENCY_CODES = {
    "RUB": "RUB",
    "CNY": "CNY",
    "RMB": "CNY",
    "РУБ": "RUB",
    "РУБ.": "RUB",
    "₽": "RUB",
}


def parse_amount(raw: str, *, default_currency: str = "RUB") -> tuple[Decimal, str]:
    """Разбирает денежную сумму с необязательным кодом валюты перед числом или после него.

    Поддерживает начальный минус и целые суммы. Для дробной суммы нужны ровно
    две цифры после запятой, точки или дефиса. Разделитель тысяч должен быть
    единым. Одиночная точка или запятая с тремя цифрами после неё неоднозначна.
    После числа допустимы код валюты, «руб.» и «₽»; код с обеих сторон
    сразу не допускается. Применяется к полям денежных сумм. Для произвольных количеств, ставок
    и процентов нужны правила разбора соответствующего поля.

    Args:
        raw: Один фрагмент с суммой, как она записана в документе.
        default_currency: Код валюты, когда он указан только в контексте поля.

    Returns:
        Точная сумма и код валюты `RUB` или `CNY`. Обозначение `RMB` даёт `CNY`.

    Raises:
        ValueError: Сумма, группировка цифр или код валюты не распознаны однозначно.
    """
    match = _AMOUNT.fullmatch(raw.strip().translate(_SPACE_TRANSLATION))
    if match is None:
        raise ValueError("Не удалось разобрать денежную сумму")

    whole = match["whole"]
    fraction = match["fraction"]
    if not whole.isdecimal():
        grouping = _GROUPED_WHOLE.fullmatch(whole)
        if grouping is None or grouping["group"] == match["separator"]:
            raise ValueError("Некорректная группировка цифр суммы")
        group_separator = grouping["group"]
        if fraction is None and group_separator in ",." and whole.count(group_separator) == 1:
            raise ValueError("Неоднозначный разделитель в денежной сумме")
        whole = whole.replace(group_separator, "")

    if match["currency"] and match["suffix"]:
        raise ValueError("Код валюты стоит и перед суммой, и после неё")
    code = match["currency"] or match["suffix"] or default_currency
    currency = _CURRENCY_CODES.get(code.upper())
    if currency is None:
        raise ValueError("Неподдерживаемый код валюты")

    decimal_text = f"{whole}.{fraction}" if fraction is not None else whole
    return Decimal(match["sign"] + decimal_text), currency
