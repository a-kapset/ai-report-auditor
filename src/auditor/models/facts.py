"""Модель комплекта: извлечённые сущности, связи между ними и комплект целиком.

Классы повторяют раздел 5 `docs/architecture.md`, подраздел «Модель комплекта».
Поля с данными из документа имеют тип `Sourced[...]`. Суммы хранятся в `Decimal`
и пишутся в JSON строками, поэтому читаются обратно без потерь.
"""

from datetime import date, time
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from auditor.models.document import ParsedDocument, PrimaryKind, Segment
from auditor.models.source import DateRange, Evidence, Sourced


class Entity(BaseModel):
    """Общая база сущностей; `evidence` указывает на строку таблицы или документ целиком."""

    id: str
    doc_id: str
    page_from: int
    page_to: int
    evidence: Evidence | None


class DocHeader(Entity):
    """Шапка и итоги одного документа пакета. Счёт исполнителя тоже описывается DocHeader.

    `period` хранит отчётный период, как он назван в документе, `fact_period`
    фактический срок оказания услуг из акта. `plan_total` это итог графы
    «предусмотрено договором», `fact_total` итог фактических затрат финансовой
    таблицы, `deduction` вычеты. `total` это итог к оплате; для ФО это
    «принято к зачёту», в старой форме ФО такого итога нет и он `absent`.
    """

    kind: Literal["act", "upd", "invoice", "content_report", "fin_report"]
    number: Sourced[str]
    doc_date: Sourced[date]
    contract_number: Sourced[str]
    contract_date: Sourced[date]
    period: Sourced[DateRange]
    fact_period: Sourced[DateRange]
    plan_total: Sourced[Decimal]
    fact_total: Sourced[Decimal]
    subtotal: Sourced[Decimal]
    deduction: Sourced[Decimal]
    vat_rate: Sourced[Decimal]
    vat: Sourced[Decimal]
    total: Sourced[Decimal]
    currency: str = "RUB"


class KitMeta(BaseModel):
    """Сведения о комплекте в целом.

    `event_window` это срок мероприятия из ТЗ, окно для дат на изображениях;
    `None`, если срока в ТЗ нет.
    """

    period: Sourced[DateRange]
    regulation_edition: Literal["old", "new"] | None
    event_window: Sourced[DateRange] | None


class WorkItem(Entity):
    """Строка калькуляции."""

    number: Sourced[str]
    name: Sourced[str]
    unit: Sourced[str]
    qty: Sourced[Decimal]
    price: Sourced[Decimal]
    amount: Sourced[Decimal]
    hours: Sourced[Decimal] | None = None
    rate: Sourced[Decimal] | None = None


class ActRow(Entity):
    """Строка акта или УПД. Строки «Итого» сюда не входят, они в DocHeader.

    `fact_amount` это стоимость по строке, с налогом, если он выделен;
    `fact_amount_net` стоимость без налога (УПД).
    """

    number: Sourced[str]
    name: Sourced[str]
    unit: Sourced[str]
    plan_qty: Sourced[Decimal]
    plan_amount: Sourced[Decimal]
    fact_qty: Sourced[Decimal]
    price: Sourced[Decimal]
    fact_amount: Sourced[Decimal]
    fact_amount_net: Sourced[Decimal] | None = None


class DocRef(BaseModel):
    """Ссылка на документ, как она написана в другом документе."""

    id: str
    kind: PrimaryKind | None
    number: Sourced[str]
    doc_date: Sourced[date]


class FinTableRow(Entity):
    """Строка финансовой таблицы. Строка «Итого» сюда не входит.

    `amount_group` это общий ключ строк, у которых факт или зачёт записан одной
    объединённой ячейкой. `currency` это валюта фактических сумм; план всегда
    в валюте договора. `pages` хранит страницы PDF с развёрнутым диапазоном.
    """

    number: Sourced[str]
    name: Sourced[str]
    unit: Sourced[str]
    qty_plan: Sourced[Decimal]
    qty_fact: Sourced[Decimal]
    plan_amount: Sourced[Decimal]
    fact_amount: Sourced[Decimal]
    accepted_amount: Sourced[Decimal]
    amount_group: str | None = None
    currency: str = "RUB"
    doc_refs: list[DocRef]
    pages: list[int]
    pages_raw: Sourced[str]


class PrimaryDoc(Entity):
    """Документ первички.

    `periods` хранит явно названные периоды («за сентябрь и октябрь»),
    `purpose` назначение платежа, `refs` ссылки на другие документы.
    Вид платежа `payment_kind` определяет извлечение по назначению.
    """

    kind: PrimaryKind
    number: Sourced[str]
    doc_date: Sourced[date]
    amount: Sourced[Decimal]
    currency: str = "RUB"
    counterparty: Sourced[str]
    inn: Sourced[str]
    periods: list[Sourced[DateRange]]
    purpose: Sourced[str]
    payment_kind: Literal["advance", "salary", "tax", "contributions", "supplier", "other"] | None
    refs: list[DocRef]


class LaborRow(BaseModel):
    """Строка бухгалтерской справки: ставка, часы и сумма."""

    rate: Sourced[Decimal]
    hours: Sourced[Decimal]
    amount: Sourced[Decimal]


class LaborStatement(Entity):
    """Бухгалтерская справка: ставка × часы."""

    primary_doc_id: str
    rows: list[LaborRow]
    total_net: Sourced[Decimal]
    vat: Sourced[Decimal]
    total_gross: Sourced[Decimal]


class Claim(BaseModel):
    """Заявленное количество; `subject` называет, к чему оно относится: «рассылок»."""

    quantity: Sourced[Decimal]
    subject: str


class ReportSection(Entity):
    """Раздел содержательного отчёта."""

    tz_number: Sourced[str]
    title: Sourced[str]
    claims: list[Claim]
    period_mentions: list[Sourced[DateRange]]
    figure_ids: list[str]


class Stamp(BaseModel):
    """Дата, время или период, найденные на изображении или в подписи к нему.

    `value` равно `None`, если значение не разбирается; `raw` хранит запись
    как есть («12:200»). `channels_agree` истинно, если OCR и модель прочитали
    одинаково; для подписи из текстового слоя всегда истинно.
    """

    kind: Literal["date", "time", "period"]
    value: date | time | DateRange | None
    raw: str
    evidence: Evidence
    parse_ok: bool
    channels_agree: bool


class Figure(Entity):
    """Одно изображение. Несколько фото одного рисунка дают несколько Figure."""

    image_id: str
    caption: Sourced[str]
    stamps: list[Stamp]


class Link(BaseModel):
    """Результат сопоставления двух сущностей.

    `right_id` равен `None`, если пары нет. Способ `partial` означает, что
    документ того же вида найден, но реквизит ссылки с ним не совпал.
    """

    kind: Literal["calc_act", "calc_fin", "docref_primary", "payment_invoice", "section_workitem"]
    left_id: str
    right_id: str | None
    method: Literal["number", "lexical", "llm", "sum", "partial"]
    score: float


class Kit(BaseModel):
    """Комплект целиком: разобранные документы, извлечённые сущности и связи.

    Связи `links` строит только `match.link`; `pipeline.run` записывает их сюда
    до записи `kit.json`.
    """

    kit_id: str
    documents: list[ParsedDocument]
    segments: list[Segment]
    meta: KitMeta
    headers: list[DocHeader]
    work_items: list[WorkItem]
    act_rows: list[ActRow]
    fin_rows: list[FinTableRow]
    primary_docs: list[PrimaryDoc]
    labor_statements: list[LaborStatement]
    sections: list[ReportSection]
    figures: list[Figure]
    links: list[Link]
