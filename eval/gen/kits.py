"""Описания комплектов, которые собирает генератор.

Стороны, реквизиты, услуги и суммы вымышленные. ИНН имеют код региона 00,
которого не существует, и верную контрольную цифру. Названия услуг сверены
с документами заказчика: строк из них в описаниях нет.
"""

from datetime import date, datetime
from decimal import Decimal

from eval.gen.spec import (
    Act,
    ContentReport,
    Contract,
    FinRef,
    FinReport,
    FinRow,
    Invoice,
    KitSpec,
    Line,
    Party,
    Payment,
    Photo,
    Section,
    TzItem,
)

CUSTOMER = Party(
    name="АНО «Центр поддержки примеров»",
    inn="0012345673",
    address="000000, г. Условный, ул. Примерная, д. 1",
)
CONTRACTOR = Party(
    name="ООО «Студия Пример»",
    inn="0076543215",
    address="000000, г. Условный, пр. Образцовый, д. 2",
)
SUPPLIER = Party(
    name="ООО «Сигнал Демо»",
    inn="0031415929",
    address="000000, г. Условный, пер. Тестовый, д. 3",
)

CONTRACT_NUMBER = "ГЕН-01/2026"

ITEMS = (
    Line("1", "Разработка программы семинара", "усл. ед.", Decimal("1"), Decimal("40000.00")),
    Line("2", "Подготовка презентационных материалов", "шт.", Decimal("12"), Decimal("2500.00")),
    Line("3", "Проведение онлайн-трансляции", "час", Decimal("4"), Decimal("7500.00")),
    Line("4", "Рассылка приглашений участникам", "шт.", Decimal("500"), Decimal("45.00")),
)
"""Калькуляция мини-комплекта: итог 122 500,00."""


def mini_clean() -> KitSpec:
    """Описывает чистый мини-комплект: все документы согласованы между собой.

    Состав: договор с ТЗ и калькуляцией, акт, счёт, содержательный отчёт
    с одним фото, финансовый отчёт с таблицей и двумя платёжными поручениями.

    Returns:
        Описание комплекта без правок и с пустым эталоном.
    """
    payments = (
        Payment(
            number="101",
            paid=date(2026, 10, 20),
            amount=Decimal("30000.00"),
            payee=SUPPLIER,
            purpose=(
                "Оплата за техническое сопровождение "
                f"онлайн-трансляции по договору № {CONTRACT_NUMBER}. НДС не облагается."
            ),
        ),
        Payment(
            number="102",
            paid=date(2026, 10, 16),
            amount=Decimal("22500.00"),
            payee=SUPPLIER,
            purpose=(
                "Оплата за рассылку приглашений "
                f"по договору № {CONTRACT_NUMBER}. НДС не облагается."
            ),
        ),
    )
    refs = {"3": (FinRef("101", date(2026, 10, 20)),), "4": (FinRef("102", date(2026, 10, 16)),)}
    fin_rows = tuple(
        FinRow(
            number=item.number,
            name=item.name,
            unit=item.unit,
            qty_plan=item.qty,
            qty_fact=item.qty,
            plan_amount=item.amount,
            fact_amount=item.amount,
            accepted_amount=item.amount,
            refs=refs.get(item.number, ()),
        )
        for item in ITEMS
    )
    return KitSpec(
        name="mini_clean",
        customer=CUSTOMER,
        contractor=CONTRACTOR,
        contract=Contract(
            number=CONTRACT_NUMBER,
            signed=date(2026, 9, 1),
            subject="услуги по подготовке и проведению обучающего онлайн-семинара",
            start=date(2026, 10, 1),
            end=date(2026, 10, 31),
            tz=(
                TzItem("1", "Разработать программу семинара."),
                TzItem("2", "Подготовить 12 презентационных материалов для участников."),
                TzItem("3", "Провести онлайн-трансляцию семинара продолжительностью 4 часа."),
                TzItem("4", "Разослать 500 приглашений участникам семинара."),
            ),
            items=ITEMS,
        ),
        act=Act(
            number="1",
            signed=date(2026, 10, 31),
            start=date(2026, 10, 1),
            end=date(2026, 10, 31),
            plan=ITEMS,
            fact=ITEMS,
        ),
        invoice=Invoice(number="17", issued=date(2026, 10, 31), lines=ITEMS),
        content_report=ContentReport(
            signed=date(2026, 10, 31),
            start=date(2026, 10, 1),
            end=date(2026, 10, 31),
            sections=(
                Section(
                    "1",
                    "Разработка программы семинара",
                    "Разработана программа семинара из четырёх тематических блоков. "
                    "Программа согласована с Заказчиком 05.10.2026.",
                ),
                Section(
                    "2",
                    "Подготовка презентационных материалов",
                    "Подготовлено 12 презентационных материалов для участников семинара.",
                ),
                Section(
                    "3",
                    "Проведение онлайн-трансляции",
                    "Онлайн-трансляция семинара проведена 22.10.2026, "
                    "продолжительность трансляции 4 часа.",
                    photos=(
                        Photo(
                            caption="Онлайн-трансляция семинара",
                            shot_at=datetime(2026, 10, 22, 11, 5),
                            seed=1,
                        ),
                    ),
                ),
                Section(
                    "4",
                    "Рассылка приглашений участникам",
                    "Разослано 500 приглашений участникам семинара "
                    "в период с 12.10.2026 по 16.10.2026.",
                ),
            ),
        ),
        fin_report=FinReport(
            signed=date(2026, 11, 5),
            start=date(2026, 10, 1),
            end=date(2026, 10, 31),
            rows=fin_rows,
            payments=payments,
        ),
    )
