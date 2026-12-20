"""Описание комплекта, из которого генератор собирает PDF.

У каждого документа свои данные: акт, счёт и финансовый отчёт не вычисляют
значения из калькуляции при сборке. Поэтому правку можно внести в один
документ, а остальные останутся прежними; так и выглядят настоящие ошибки
подрядчика. Согласованный комплект собирает функция из `kits.py`.

Все классы неизменяемые: правка создаёт новое описание через `dataclasses.replace`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from eval.gen.fmt import KOPECK


@dataclass(frozen=True)
class Party:
    """Сторона договора или контрагент по первичке."""

    name: str
    inn: str
    """ИНН из 10 цифр с верной контрольной цифрой и кодом региона 00, которого не существует."""
    address: str


@dataclass(frozen=True)
class Line:
    """Строка калькуляции, акта или счёта."""

    number: str
    name: str
    unit: str
    qty: Decimal
    price: Decimal

    @property
    def amount(self) -> Decimal:
        """Стоимость строки: количество на цену, округлённое до копеек."""
        return (self.qty * self.price).quantize(KOPECK, rounding=ROUND_HALF_UP)


def total(lines: Sequence[Line]) -> Decimal:
    """Складывает стоимости строк.

    Args:
        lines: Строки документа.

    Returns:
        Итог по строкам.
    """
    return sum((line.amount for line in lines), Decimal("0"))


@dataclass(frozen=True)
class TzItem:
    """Пункт технического задания."""

    number: str
    text: str


@dataclass(frozen=True)
class Contract:
    """Договор с техническим заданием и калькуляцией."""

    number: str
    signed: date
    subject: str
    start: date
    end: date
    tz: tuple[TzItem, ...]
    items: tuple[Line, ...]


@dataclass(frozen=True)
class Act:
    """Акт сдачи-приёмки: по каждой строке план из договора и факт.

    `start` и `end` задают период оказания услуг, как он назван в акте.
    """

    number: str
    signed: date
    start: date
    end: date
    plan: tuple[Line, ...]
    fact: tuple[Line, ...]


@dataclass(frozen=True)
class Invoice:
    """Счёт исполнителя на оплату."""

    number: str
    issued: date
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Photo:
    """Фотография в содержательном отчёте.

    Изображение рисуется из `seed`; одинаковый `seed` даёт одинаковую картинку,
    на этом строится правка «дублирование изображения». Дата и время съёмки
    пишутся поверх картинки и в подписи к ней.
    """

    caption: str
    shot_at: datetime
    seed: int


@dataclass(frozen=True)
class Section:
    """Раздел содержательного отчёта по пункту ТЗ."""

    number: str
    title: str
    text: str
    photos: tuple[Photo, ...] = ()


@dataclass(frozen=True)
class ContentReport:
    """Содержательный отчёт исполнителя; `start` и `end` задают отчётный период из шапки."""

    signed: date
    start: date
    end: date
    sections: tuple[Section, ...]


@dataclass(frozen=True)
class Payment:
    """Платёжное поручение исполнителя поставщику."""

    number: str
    paid: date
    amount: Decimal
    payee: Party
    purpose: str


@dataclass(frozen=True)
class FinRef:
    """Ссылка на документ первички, как она записана в строке финансовой таблицы.

    Ссылка хранит свои номер и дату: документа с ними в отчёте может не быть,
    или его реквизиты могут отличаться.
    """

    number: str
    dated: date


@dataclass(frozen=True)
class FinRow:
    """Строка финансовой таблицы.

    Страницы документов из `refs` генератор находит при сборке по номеру
    платёжного поручения в `FinReport.payments`. Если такого нет, графа пуста.
    """

    number: str
    name: str
    unit: str
    qty_plan: Decimal
    qty_fact: Decimal
    plan_amount: Decimal
    fact_amount: Decimal
    accepted_amount: Decimal
    refs: tuple[FinRef, ...] = ()


@dataclass(frozen=True)
class FinReport:
    """Финансовый отчёт: таблица расходов и первичка в одном файле.

    `start` и `end` задают отчётный период из шапки отчёта.
    """

    signed: date
    start: date
    end: date
    rows: tuple[FinRow, ...]
    payments: tuple[Payment, ...]


@dataclass(frozen=True)
class GoldRecord:
    """Замечание, которое система должна выдать на внесённую правку.

    Поля повторяют эталон замечаний 2.1. Номер записи, имя комплекта и страницу
    генератор проставляет при сборке: страница та, на которой в документе `doc`
    стоит текст `anchor`. Поэтому эталон не расходится с вёрсткой.
    """

    doc: Literal["акт", "упд", "счёт", "со", "фо"]
    anchor: str
    type: str
    channel: Literal["text", "image"]
    basis: str
    text: str
    check_id: str | None
    core: bool = True


@dataclass(frozen=True)
class KitSpec:
    """Описание комплекта целиком.

    `invoice` равен `None`, если счёт из комплекта удалён. `gold` перечисляет
    правки, внесённые в согласованный комплект; у чистого комплекта он пуст.
    """

    name: str
    customer: Party
    contractor: Party
    contract: Contract
    act: Act
    invoice: Invoice | None
    content_report: ContentReport
    fin_report: FinReport
    gold: tuple[GoldRecord, ...] = ()
