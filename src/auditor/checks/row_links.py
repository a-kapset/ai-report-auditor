"""Общее для проверок строк B02 и B03: связи с калькуляцией, виды документов, запись чисел.

Сопоставление пишет связь строки калькуляции со строкой акта, УПД или финансовой
таблицы (`calc_act`, `calc_fin`). Сводную строку оно связывает с несколькими
строками калькуляции. Направление связи здесь не важно: какая из сторон строка
калькуляции, видно по идентификатору.

Строкой без пары в калькуляции считается строка, у которой нет связи с найденной
парой, если связи этого вида в комплекте вообще есть. Без них сопоставление
этих документов не выполнялось, и о составе строк судить нельзя.

Модуль проверок не регистрирует.
"""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Any, Literal

from auditor.config import RuleParams
from auditor.models import ActRow, DocHeader, Entity, Evidence, Kit, Sourced
from auditor.normalize import normalize_unit

RowLinkKind = Literal["calc_act", "calc_fin"]

SEGMENT_KINDS = {
    "act": "act",
    "upd": "upd",
    "fin_title": "fin_report",
    "fin_table": "fin_report",
    "content_report": "content_report",
}
"""Вид документа по назначению части файла, если у документа нет шапки."""

PLACE = {
    "act": "в акте",
    "upd": "в УПД",
    "fin_report": "в финансовом отчёте",
    "content_report": "в содержательном отчёте",
}
"""Где стоит значение: для текста замечания."""

OF_DOCUMENT = {
    "act": "акта",
    "upd": "УПД",
    "fin_report": "финансового отчёта",
}
"""Название документа в родительном падеже: «строка 3 акта»."""

_UNIT_NOISE = re.compile(r"[\s.\-]")
_CODE = re.compile(r"(?<![A-Za-zА-Яа-яЁё])[A-Z]{1,3}(?![A-Za-zА-Яа-яЁё])")
_DIGITS = re.compile(r"\d+")
_THOUSANDS = re.compile(r"(?<=\d)[   ](?=\d{3}(?!\d))")


@dataclass
class RowLinks:
    """Связи строк одного вида с калькуляцией.

    Attributes:
        items_of: Строка документа → строки калькуляции с оценкой связи.
        rows_of: Строка калькуляции → строки документа с оценкой связи.
        active: Есть ли в комплекте связи этого вида.
    """

    items_of: dict[str, dict[str, float]] = field(default_factory=dict)
    rows_of: dict[str, dict[str, float]] = field(default_factory=dict)
    active: bool = False

    def single_item(self, row_id: str) -> tuple[str, float] | None:
        """Возвращает единственную пару строки в калькуляции.

        Args:
            row_id: Строка документа.

        Returns:
            Строка калькуляции и оценка связи; `None`, если пары нет или строка сводная.
        """
        items = self.items_of.get(row_id, {})
        if len(items) != 1:
            return None
        [(item_id, score)] = items.items()
        return item_id, score


def row_links(kit: Kit, kind: RowLinkKind) -> RowLinks:
    """Собирает связи строк акта, УПД или финансовой таблицы с калькуляцией.

    Args:
        kit: Комплект.
        kind: `calc_act` для строк акта и УПД, `calc_fin` для строк финансовой таблицы.

    Returns:
        Связи в обе стороны; связь без пары отмечает только, что связи этого вида есть.
    """
    rows = {row.id for row in (kit.act_rows if kind == "calc_act" else kit.fin_rows)}
    items = {item.id for item in kit.work_items}
    result = RowLinks()
    for link in kit.links:
        if link.kind != kind:
            continue
        result.active = True
        ends = (link.left_id, link.right_id)
        item_id = next((end for end in ends if end in items), None)
        row_id = next((end for end in ends if end in rows), None)
        if item_id is None or row_id is None:
            continue
        result.items_of.setdefault(row_id, {})[item_id] = link.score
        result.rows_of.setdefault(item_id, {})[row_id] = link.score
    return result


def document_kinds(kit: Kit) -> dict[str, str]:
    """Определяет вид документа по `doc_id`: по шапке, а без неё по частям файла.

    Args:
        kit: Комплект.

    Returns:
        Вид документа (`act`, `upd`, `fin_report`, `content_report`) по `doc_id`.
    """
    kinds: dict[str, str] = {}
    for segment in kit.segments:
        if segment.kind in SEGMENT_KINDS:
            kinds.setdefault(segment.doc_id, SEGMENT_KINDS[segment.kind])
    for header in kit.headers:
        kinds[header.doc_id] = header.kind
    return kinds


def grounded[T](value: Sourced[T] | None) -> T | None:
    """Возвращает значение, подтверждённое цитатой.

    Args:
        value: Извлечённое значение или `None`, если поля нет.

    Returns:
        Значение со статусом `grounded` и основанием; иначе `None`.
    """
    if value is None or value.status != "grounded" or value.evidence is None:
        return None
    return value.value


def evidence_of(value: Sourced[Any] | None) -> Evidence | None:
    """Возвращает основание подтверждённого значения или `None`."""
    if value is None or value.status != "grounded":
        return None
    return value.evidence


def tolerance(params: RuleParams, name: str, check_id: str) -> Decimal:
    """Читает денежный допуск из параметров правила.

    Args:
        params: Параметры правила.
        name: Имя параметра; без него допуск 0,01.
        check_id: Проверка, для текста ошибки.

    Returns:
        Неотрицательный конечный допуск.

    Raises:
        ValueError: Допуск задан не числом, отрицательным или бесконечным значением.
    """
    raw = params.get(name, "0.01")
    if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
        raise ValueError(f"Допуск {name} в {check_id} задаётся точным десятичным числом")
    try:
        value = Decimal(raw)
    except InvalidOperation as error:
        raise ValueError(
            f'Некорректный допуск {name} в {check_id}. Укажите число с точкой, например "0.01".'
        ) from error
    if not value.is_finite() or value < 0:
        raise ValueError(f"Допуск {name} в {check_id} должен быть конечным и неотрицательным")
    return value


def unit_keys(synonyms: Sequence[Sequence[str]]) -> dict[str, str]:
    """Готовит словарь синонимов единиц измерения.

    Args:
        synonyms: Группы равнозначных записей, например `[["шт", "штука"]]`.

    Returns:
        Ключ записи → ключ первой записи группы.
    """
    mapping: dict[str, str] = {}
    for group in synonyms:
        keys = [_unit_text(item) for item in group]
        for key in keys:
            mapping[key] = keys[0]
    return mapping


def same_unit(left: str, right: str, synonyms: dict[str, str]) -> bool | None:
    """Сравнивает единицы измерения без регистра, точек, пробелов и дефисов.

    Args:
        left: Единица в документе.
        right: Единица в калькуляции.
        synonyms: Словарь из `unit_keys`.

    Returns:
        Совпадают ли единицы; `None`, если одна из записей не разбирается.
    """
    try:
        keys = [_unit_text(normalize_unit(unit)) for unit in (left, right)]
    except ValueError:
        return None
    first, second = (synonyms.get(key, key) for key in keys)
    return first == second


def same_hard_tokens(left: str, right: str) -> bool:
    """Сравнивает жёсткие токены наименований: латинские буквы-коды и числа.

    Буквы-коды (S, M, XL) должны совпасть всегда. Числа сравниваются, только
    если они есть в обоих наименованиях: «5 статей» и «пять статей» не расходятся.

    Args:
        left: Наименование в документе.
        right: Наименование в калькуляции.

    Returns:
        Истина, если жёсткие токены не противоречат друг другу.
    """
    codes = [set(_CODE.findall(name)) for name in (left, right)]
    numbers = [set(_DIGITS.findall(_THOUSANDS.sub("", name))) for name in (left, right)]
    if codes[0] != codes[1]:
        return False
    return not (numbers[0] and numbers[1]) or numbers[0] == numbers[1]


def unit_price(amount: Decimal, qty: Decimal) -> Decimal | None:
    """Считает цену единицы: сумма, делённая на количество, до копеек.

    Args:
        amount: Сумма строки.
        qty: Количество.

    Returns:
        Цена с округлением `ROUND_HALF_UP`; `None` при нулевом или отрицательном количестве.
    """
    if qty <= 0:
        return None
    parts = Decimal(round_kopecks(Fraction(amount) / Fraction(qty))).as_tuple()
    return Decimal((parts.sign, parts.digits, -2))


def price_differs(amount: Decimal, qty: Decimal, price: Decimal, limit: Decimal) -> bool:
    """Проверяет, что сумма строки не получается из цены калькуляции.

    Строка согласована, если сумма равна цене, умноженной на количество, в пределах
    допуска, либо если цена равна сумме, делённой на количество и округлённой
    до копеек (как в A01).

    Args:
        amount: Сумма строки.
        qty: Количество.
        price: Цена единицы по калькуляции.
        limit: Денежный допуск.

    Returns:
        Истина, если цена единицы расходится с калькуляцией.
    """
    computed = unit_price(amount, qty)
    if computed is None:
        return False
    delta = abs(Fraction(amount) - Fraction(price) * Fraction(qty))
    return delta > Fraction(limit) and not within_tolerance(computed, price, limit)


def document_amount(field: Sourced[Decimal] | None, owner: Entity) -> Decimal | None:
    """Возвращает подтверждённую сумму с основанием на странице её сущности."""
    if field is None or (evidence := evidence_of(field)) is None:
        return None
    if evidence.doc_id != owner.doc_id or not owner.page_from <= evidence.page <= owner.page_to:
        return None
    return field.value


def upd_subtotal_basis(header: DocHeader) -> Literal["net", "gross"] | None:
    """Читает явную подпись налоговой базы «всего» из основания суммы."""
    evidence = header.subtotal.evidence
    if evidence is None or document_amount(header.subtotal, header) is None:
        return None
    marker = re.match(
        r"\s*(?:всего|итого)\b\s*(?:[:,–—-]\s*)?(?:\(\s*)?"
        r"(без|с|включая)\s+(?:уч[её]т(?:а|ом)\s+)?(?:ндс|налог(?:а|ом)?)\b",
        evidence.quote,
        re.IGNORECASE,
    )
    if marker is None:
        return None
    return "net" if marker[1].casefold() == "без" else "gross"


def upd_without_deduction(header: DocHeader) -> bool:
    """Вычета нет или в своём документе прямо подтверждён нулевой вычет."""
    return header.kind == "upd" and (
        header.deduction.status == "absent" or document_amount(header.deduction, header) == 0
    )


def upd_net_totals(header: DocHeader, limit: Decimal) -> tuple[Decimal, Decimal] | None:
    """Распознаёт отдельные итоги УПД без и с НДС по подтверждённым суммам."""
    if not upd_without_deduction(header) or upd_subtotal_basis(header) == "gross":
        return None
    subtotal = document_amount(header.subtotal, header)
    vat = document_amount(header.vat, header)
    total = document_amount(header.total, header)
    if subtotal is None or vat is None or total is None or vat <= 0:
        return None
    if not within_tolerance(sum_money((subtotal, vat)), total, limit):
        return None
    return subtotal, total


def upd_net_field(row: ActRow) -> Sourced[Decimal] | None:
    """Берёт нетто только с подтверждением на страницах строки УПД."""
    field = row.fact_amount_net
    return field if document_amount(field, row) is not None else None


def upd_gross_field(row: ActRow) -> Sourced[Decimal] | None:
    """Возвращает графу с НДС, если она не повторяет ту же ячейку нетто."""
    gross = row.fact_amount
    amount = document_amount(gross, row)
    if amount is None:
        return None
    net = upd_net_field(row)
    if net is not None and net.value == amount and net.evidence == gross.evidence:
        return None
    return gross


def inferred_upd_gross(
    kit: Kit, kinds: dict[str, str], limit: Decimal
) -> dict[str, Decimal | None]:
    """Находит суммы для сверки при ненадёжной графе с НДС в УПД.

    Остаток для одной строки имеет приоритет. Если заполненная графа расходится
    с итогом, пересчёт ведётся только от проверенного нетто. Расчётное значение
    используется при сравнении и не меняет извлечённые поля и их основания.
    Ключ со значением None исключает неверную графу без подстановки суммы.
    """
    rows: dict[str, list[ActRow]] = defaultdict(list)
    for row in kit.act_rows:
        if kinds.get(row.doc_id) == "upd":
            rows[row.doc_id].append(row)

    inferred: dict[str, Decimal | None] = {}
    for doc_id, positions in rows.items():
        headers = [header for header in kit.headers if header.doc_id == doc_id]
        if len(headers) != 1:
            continue
        header = headers[0]
        totals = upd_net_totals(header, limit)
        if totals is None or not all(
            header.page_from <= row.page_from <= row.page_to <= header.page_to for row in positions
        ):
            continue
        if len({row.id for row in positions}) != len(positions):
            continue
        inferred.update(_gross_replacements(header, positions, totals, limit))
    return inferred


def _gross_replacements(
    header: DocHeader, rows: list[ActRow], totals: tuple[Decimal, Decimal], limit: Decimal
) -> dict[str, Decimal | None]:
    """Выбирает суммы для сверки УПД. None исключает ненадёжную графу строки."""
    subtotal, total = totals
    if subtotal <= 0 or total <= subtotal:
        return {}

    printed = {
        row.id: gross
        for row in rows
        if (gross := document_amount(row.fact_amount, row)) is not None
    }
    complete = len(printed) == len(rows)
    if complete and within_tolerance(sum_money(list(printed.values())), total, limit):
        return {}
    observed_net = {
        row.id: net
        for row in rows
        if (net := document_amount(row.fact_amount_net, row)) is not None
    }
    copied = [row_id for row_id, gross in printed.items() if observed_net.get(row_id) == gross]
    rejected = dict.fromkeys(copied or printed) if complete and observed_net else {}

    nets: dict[str, Decimal] = {}
    for row in rows:
        net = observed_net.get(row.id)
        if net is None or net < 0 or printed.get(row.id, net) < net:
            return rejected
        nets[row.id] = net
    net_total = sum_money(list(nets.values()))
    if not within_tolerance(net_total, subtotal, limit):
        return rejected

    # Полная графа нетто сошлась с итогом, а брутто нет. Остальные суммы
    # с НДС сохраняем только после успешной сверки с учётом замены.
    rejected = dict.fromkeys(printed) if complete else {}
    rate = document_amount(header.vat_rate, header)
    vat = document_amount(header.vat, header)
    assert vat is not None
    if rate is not None:
        expected_cents = round_kopecks(Fraction(subtotal) * Fraction(rate) / 100)
        if rate < 0 or abs(Fraction(vat) - Fraction(expected_cents, 100)) > Fraction(limit):
            return rejected

    missing = [row_id for row_id, net in nets.items() if printed.get(row_id, net) == net]
    known = {row_id: gross for row_id, gross in printed.items() if row_id not in missing}
    if len(missing) == 1 and (complete or net_total == subtotal):
        row_id = missing[0]
        rest = sum_money([total, *(value.copy_negate() for value in known.values())])
        return {row_id: rest} if 0 < nets[row_id] <= rest else rejected
    if not complete:
        return {}

    # Если копии нетто локализуют проблему, сначала сохраняем прочие суммы.
    factor = Fraction(total) / Fraction(subtotal)
    calculated: dict[str, Decimal | None] = {
        row_id: _rounded_gross(nets[row_id], factor) for row_id in (missing or nets)
    }
    if missing and known:
        combined = [
            *known.values(),
            *(value for value in calculated.values() if value is not None),
        ]
        if not within_tolerance(sum_money(combined), total, limit):
            return rejected
    return calculated


def _rounded_gross(net: Decimal, factor: Fraction) -> Decimal:
    """Применяет отношение итогов к нетто с денежным округлением."""
    parts = Decimal(round_kopecks(Fraction(net) * factor)).as_tuple()
    return Decimal((parts.sign, parts.digits, -2))


def within_tolerance(left: Decimal, right: Decimal, limit: Decimal) -> bool:
    """Сравнивает числа с включительным допуском без потери дробных разрядов."""
    return abs(Fraction(left) - Fraction(right)) <= Fraction(limit)


def sum_money(values: Sequence[Decimal]) -> Decimal:
    """Складывает суммы с локальной точностью, достаточной для всех разрядов.

    Args:
        values: Непустая последовательность денежных сумм.

    Returns:
        Точная сумма всех значений.
    """
    lowest_place = min(value.adjusted() + 1 - len(value.as_tuple().digits) for value in values)
    highest_place = max(value.adjusted() for value in values)
    with localcontext(prec=highest_place - lowest_place + len(str(len(values))) + 1):
        return sum(values, Decimal(0))


def round_kopecks(value: Fraction) -> int:
    """Округляет дробь до копеек по ROUND_HALF_UP без округления частного.

    Args:
        value: Точная денежная сумма в рублях.

    Returns:
        Целое число копеек.
    """
    in_kopecks = value * 100
    numerator, denominator = in_kopecks.as_integer_ratio()
    rounded, remainder = divmod(abs(numerator), denominator)
    if remainder * 2 >= denominator:
        rounded += 1
    return -rounded if numerator < 0 else rounded


def quantity_text(value: Decimal) -> str:
    """Записывает количество: «1 500», «2,5»."""
    whole, _, fraction = format(value, "f").partition(".")
    fraction = fraction.rstrip("0")
    return _group(whole) + (f",{fraction}" if fraction else "")


def money_text(value: Decimal) -> str:
    """Записывает сумму: «302 500,00»."""
    whole, _, fraction = format(value, "f").partition(".")
    return f"{_group(whole)},{fraction.rstrip('0').ljust(2, '0')}"


def _group(whole: str) -> str:
    """Разбивает целую часть числа на группы по три цифры."""
    sign, digits = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    groups = []
    while len(digits) > 3:
        groups.insert(0, digits[-3:])
        digits = digits[:-3]
    groups.insert(0, digits)
    return sign + " ".join(groups)


def _unit_text(unit: str) -> str:
    """Ключ единицы: нижний регистр без точек, пробелов и дефисов."""
    return _UNIT_NOISE.sub("", unit.casefold())
