"""Правки, которые делают из чистого комплекта комплект с ошибкой.

Каждая правка меняет один документ описания и записывает в эталон замечания,
которые должна выдать система: проверку ядра, документ и место. Проверки
выбраны по таблице ядра (`docs/architecture.md`, раздел 6). Если правка
задевает несколько значений, на каждое расходящееся значение своя запись,
как требует B02.

Правка принимает описание комплекта и имя, под которым комплект будет
собран, и возвращает новое описание; исходное не меняется.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from eval.gen.fmt import format_amount, format_date, format_qty
from eval.gen.spec import GoldRecord, Invoice, KitSpec, Line, total


def invoice_sum(kit: KitSpec, name: str) -> KitSpec:
    """Замена суммы в счёте: цена строки 3 вместо 7 500,00 стоит 8 750,00.

    Итог счёта расходится с итогом акта и суммой «принято к зачёту» в ФО.
    Внутри счёта арифметика сходится, поэтому замечание одно, от B01.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект с изменённым счётом и одной записью эталона.
    """
    invoice = _invoice(kit)
    lines = _with_line(invoice.lines, "3", price=Decimal("8750.00"))
    record = GoldRecord(
        doc="счёт",
        anchor="Всего к оплате",
        type="B",
        channel="text",
        basis="С",
        text=(
            f"Сумма счёта {format_amount(total(lines))} не совпадает с итогом акта "
            f"{format_amount(total(kit.act.fact))} и суммой «принято к зачёту» "
            f"в финансовом отчёте {format_amount(_accepted(kit))}."
        ),
        check_id="B01",
    )
    return replace(kit, name=name, invoice=replace(invoice, lines=lines), gold=(record,))


def act_qty(kit: KitSpec, name: str) -> KitSpec:
    """Замена количества в акте: по строке 2 фактически 10 вместо 12.

    Вместе с количеством меняются стоимость строки и итог акта. Отсюда три
    замечания: B02 по количеству, B02 по стоимости и B01 по итогу.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект с изменённым актом и тремя записями эталона.
    """
    fact = _with_line(kit.act.fact, "2", qty=Decimal("10"))
    edited = _line(fact, "2")
    original = _line(kit.act.fact, "2")
    fin_row = next(row for row in kit.fin_report.rows if row.number == "2")
    records = (
        GoldRecord(
            doc="акт",
            anchor="АКТ №",
            type="B",
            channel="text",
            basis="С",
            text=(
                f"Фактическое количество по строке 2 в акте {format_qty(edited.qty)}, "
                f"в финансовом отчёте {format_qty(fin_row.qty_fact)}, "
                f"в содержательном отчёте {format_qty(original.qty)}."
            ),
            check_id="B02",
        ),
        GoldRecord(
            doc="акт",
            anchor="АКТ №",
            type="B",
            channel="text",
            basis="С",
            text=(
                f"Фактическая стоимость по строке 2 в акте {format_amount(edited.amount)}, "
                f"в финансовом отчёте {format_amount(fin_row.plan_amount)}."
            ),
            check_id="B02",
        ),
        GoldRecord(
            doc="акт",
            anchor="АКТ №",
            type="B",
            channel="text",
            basis="С",
            text=(
                f"Итог акта {format_amount(total(fact))} не совпадает с суммой счёта "
                f"{format_amount(total(_invoice(kit).lines))} и суммой «принято к зачёту» "
                f"в финансовом отчёте {format_amount(_accepted(kit))}."
            ),
            check_id="B01",
        ),
    )
    return replace(kit, name=name, act=replace(kit.act, fact=fact), gold=records)


def fin_month(kit: KitSpec, name: str) -> KitSpec:
    """Подмена месяца: в шапке финансового отчёта сентябрь вместо октября.

    Период комплекта берётся из акта, поэтому расходится только ФО (C01).

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект с изменённым финансовым отчётом и одной записью эталона.
    """
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    record = GoldRecord(
        doc="фо",
        anchor="Отчётный период",
        type="C",
        channel="text",
        basis="С",
        text=(
            f"Отчётный период финансового отчёта с {format_date(start)} по {format_date(end)} "
            f"не совпадает с периодом комплекта с {format_date(kit.act.start)} "
            f"по {format_date(kit.act.end)}."
        ),
        check_id="C01",
    )
    report = replace(kit.fin_report, start=start, end=end)
    return replace(kit, name=name, fin_report=report, gold=(record,))


def no_payment(kit: KitSpec, name: str) -> KitSpec:
    """Удаление документа: платёжного поручения № 102 в отчёте нет.

    Строка финансовой таблицы по-прежнему ссылается на него, графа страниц
    пуста. Замечание «документ не найден» выдаёт B04.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект без одного платёжного поручения и с одной записью эталона.
    """
    removed = "102"
    row = next(row for row in kit.fin_report.rows if any(r.number == removed for r in row.refs))
    ref = next(ref for ref in row.refs if ref.number == removed)
    payments = tuple(p for p in kit.fin_report.payments if p.number != removed)
    record = GoldRecord(
        doc="фо",
        anchor=f"п/п № {removed}",
        type="B",
        channel="text",
        basis="С",
        text=(
            f"Платёжное поручение № {removed} от {format_date(ref.dated)}, названное "
            f"в строке {row.number} финансового отчёта, в отчёте не найдено."
        ),
        check_id="B04",
    )
    report = replace(kit.fin_report, payments=payments)
    return replace(kit, name=name, fin_report=report, gold=(record,))


def photo_dup(kit: KitSpec, name: str) -> KitSpec:
    """Дублирование изображения: фото из раздела 3 приложено и к разделу 4.

    Картинка та же, меняется только подпись. Одинаковые изображения ловит I01.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект с повторённым фото и одной записью эталона.
    """
    sections = kit.content_report.sections
    photo = sections[2].photos[0]
    copy = replace(photo, caption=sections[3].title)
    edited = (*sections[:3], replace(sections[3], photos=(copy,)), *sections[4:])
    record = GoldRecord(
        doc="со",
        anchor="Рисунок 2.",
        type="I",
        channel="image",
        basis="С",
        text=(
            f"Рисунок 2 в разделе {sections[3].number} повторяет рисунок 1 из раздела "
            f"{sections[2].number}: одно изображение приложено к разным пунктам отчёта."
        ),
        check_id="I01",
    )
    report = replace(kit.content_report, sections=edited)
    return replace(kit, name=name, content_report=report, gold=(record,))


def photo_swap(kit: KitSpec, name: str) -> KitSpec:
    """Подмена изображения: в разделе 3 другое фото, снятое 15.09.2026.

    Дата на фото и в подписи лежит вне периода комплекта, это ловит G01.
    Текст раздела не меняется.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта с ошибкой.

    Returns:
        Комплект с подменённым фото и одной записью эталона.
    """
    sections = kit.content_report.sections
    photo = replace(sections[2].photos[0], seed=7, shot_at=datetime(2026, 9, 15, 14, 20))
    edited = (*sections[:2], replace(sections[2], photos=(photo,)), *sections[3:])
    record = GoldRecord(
        doc="со",
        anchor="Рисунок 1.",
        type="G",
        channel="image",
        basis="Р 6.1",
        text=(
            f"Дата на фото {format_date(photo.shot_at.date())} вне отчётного периода "
            f"с {format_date(kit.act.start)} по {format_date(kit.act.end)}."
        ),
        check_id="G01",
    )
    report = replace(kit.content_report, sections=edited)
    return replace(kit, name=name, content_report=report, gold=(record,))


def no_invoice(kit: KitSpec, name: str) -> KitSpec:
    """Удаление счёта исполнителя.

    Замечаний не ожидается: без счёта система пропускает проверки,
    которым он нужен, и называет причину в блоке пропущенных проверок.
    Комплект проверяет, что отсутствие документа не даёт ложных замечаний.

    Args:
        kit: Согласованный комплект.
        name: Имя комплекта.

    Returns:
        Комплект без счёта и с пустым эталоном.
    """
    return replace(kit, name=name, invoice=None, gold=())


EDITS: dict[str, Callable[[KitSpec, str], KitSpec]] = {
    "mini_invoice_sum": invoice_sum,
    "mini_act_qty": act_qty,
    "mini_fin_month": fin_month,
    "mini_no_payment": no_payment,
    "mini_photo_dup": photo_dup,
    "mini_photo_swap": photo_swap,
    "mini_no_invoice": no_invoice,
}
"""Правки по имени комплекта, который из них получается."""


def _with_line(lines: tuple[Line, ...], number: str, **changes: Decimal) -> tuple[Line, ...]:
    """Меняет поля одной строки документа.

    Args:
        lines: Строки документа.
        number: Номер строки, которую нужно изменить.
        **changes: Новые значения полей строки.

    Returns:
        Строки документа, в которых изменена одна строка.
    """
    return tuple(replace(line, **changes) if line.number == number else line for line in lines)


def _line(lines: tuple[Line, ...], number: str) -> Line:
    """Находит строку документа по номеру.

    Args:
        lines: Строки документа.
        number: Номер строки.

    Returns:
        Строка с этим номером.
    """
    return next(line for line in lines if line.number == number)


def _invoice(kit: KitSpec) -> Invoice:
    """Возвращает счёт комплекта.

    Args:
        kit: Комплект, в котором счёт есть.

    Returns:
        Счёт исполнителя.

    Raises:
        ValueError: В комплекте нет счёта.
    """
    if kit.invoice is None:
        raise ValueError(f"В комплекте {kit.name} нет счёта, правку к нему применить нельзя.")
    return kit.invoice


def _accepted(kit: KitSpec) -> Decimal:
    """Складывает графу «принято к зачёту» финансовой таблицы.

    Args:
        kit: Комплект.

    Returns:
        Итог графы.
    """
    return sum((row.accepted_amount for row in kit.fin_report.rows), Decimal("0"))
