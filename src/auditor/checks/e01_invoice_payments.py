"""Проверяет счета и оплату с учётом направленных связей первички."""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import get_args

from auditor.checks import check
from auditor.checks.primary_data import (
    comparison,
    confirmed,
    field_number,
    incomplete_primary,
    missing_side,
    number_key,
    primary_area,
    primary_side,
    primary_targets,
    protect_vlm,
    same_requisites,
)
from auditor.config import RuleParams
from auditor.models import Compared, DocRef, Entity, Finding, Kit, Link, PrimaryDoc, PrimaryKind

_ID = "E01_invoice_payments"
_PAYROLL = {"salary", "tax", "contributions"}
_INVOICE_LABEL = (
    r"\b(?:по\s+сч[её]ту(?:\s+на\s+оплату)?|оплата\s+сч[её]та|сч[её]т\s+на\s+оплату)\s*№\s*"
)
_SUPPLIER = re.compile(
    r"\b(?:поставщик|подрядчик|соисполнител)\w*\b|" + _INVOICE_LABEL, re.IGNORECASE
)
_PAYROLL_PURPOSE = re.compile(
    r"\b(?:зарплат\w*|заработн\w+\s+плат\w*|оплат\w*\s+труда|з\s*/\s*п)\b", re.IGNORECASE
)
_PURPOSE_INVOICE = re.compile(
    _INVOICE_LABEL + r"([^\W_]+(?:[./_-][^\W_]+)*)\s*[.;]?\s*$", re.IGNORECASE
)
_DATE_OR_AMOUNT = re.compile(r"\d{1,2}([./-])\d{1,2}\1\d{2,4}|\d{4}-\d{2}-\d{2}|\d+[.]\d{2}")


@dataclass(frozen=True)
class _PurposeReference:
    """Номер счёта из назначения с собственным основанием платёжки."""

    number: str
    side: Compared


type _InvoiceReference = DocRef | _PurposeReference


@check(id=_ID, type="E", needs=["primary_docs"], optional=["fin_rows", "links"])
def invoice_payments(kit: Kit, params: RuleParams) -> list[Finding]:
    """Проверяет оплату названных счетов и счёт, на который ссылается платёж."""
    invoices = {doc.id: doc for doc in kit.primary_docs if doc.kind == "invoice"}
    payments: dict[str, PrimaryDoc] = {}
    references: dict[str, list[_InvoiceReference]] = {}
    for doc in kit.primary_docs:
        if doc.kind != "payment_order" or doc.payment_kind in _PAYROLL:
            continue
        refs = _invoice_refs(doc)
        if doc.payment_kind == "advance" and not _supplier_advance(doc, refs):
            continue
        payments[doc.id] = doc
        references[doc.id] = refs
    outgoing = _payment_links(kit, invoices, payments)
    guarantees = _guarantees(kit, invoices, params)
    incoming: dict[str, list[Link]] = defaultdict(list)
    for links in outgoing.values():
        for doc_id, link in links.items():
            incoming[doc_id].append(link)

    result = []
    for invoice_id, (side, named_score) in _named_invoices(kit, invoices).items():
        relevant = incoming.get(invoice_id, [])
        if invoice_id in guarantees or any(
            _confirms_payment(
                link,
                outgoing[link.left_id],
                payments[link.left_id],
                references[link.left_id],
                invoices,
            )
            for link in relevant
        ):
            continue
        # Одна платёжка может перечислять несколько счетов. Слабая связь
        # с одним из них не отменяет явных ссылок на остальные.
        invoice = invoices[invoice_id]
        possible: dict[str, Compared | None] = {}
        for key, payment in payments.items():
            if references[key]:
                for ref in references[key]:
                    if _matches(ref, payment, invoice):
                        possible[key] = _reference_side(ref, payment, "Назначение платежа")
                        break
            elif not outgoing.get(key) and _compatible_currency(payment, invoice):
                possible[key] = primary_side(payment)
        uncertain = bool(relevant or possible)
        incomplete = incomplete_primary(kit)
        other = primary_side(invoices[invoice_id])
        extra = [other] if other else []
        if uncertain:
            message = (
                "Проверьте оплату счёта: связь с платёжным поручением не подтверждена однозначно."
            )
            for key in sorted({link.left_id for link in relevant} | set(possible)):
                if source := possible.get(key) or primary_side(payments[key]):
                    extra.append(source)
        else:
            message = "Платёжное поручение или гарантийное письмо к счёту не найдено."
        if incomplete:
            message += " Первичка прочитана не полностью."
        result.append(
            Finding(
                check_id=_ID,
                message=message,
                compared=[side, *extra, missing_side(primary_area(kit))],
                confidence=min([named_score, *(link.score for link in relevant)]),
                bucket="manual" if uncertain or incomplete else None,
            )
        )

    seen: set[tuple[str, str | None, object]] = set()
    for payment in sorted(payments.values(), key=lambda doc: doc.id):
        for ref in references[payment.id]:
            issued = confirmed(ref.doc_date, payment) if isinstance(ref, DocRef) else None
            number = field_number(ref.number, payment) if isinstance(ref, DocRef) else ref.number
            key = (payment.id, number, issued.value if issued else None)
            if key in seen:
                continue
            seen.add(key)
            if finding := _invoiced(kit, payment, ref, list(invoices.values())):
                result.append(finding)
    return [protect_vlm(finding) for finding in result]


def _payment_links(
    kit: Kit, invoices: dict[str, PrimaryDoc], payments: dict[str, PrimaryDoc]
) -> dict[str, dict[str, Link]]:
    """Отбирает связи только от платёжного поручения к счёту в той же валюте."""
    links: dict[str, dict[str, Link]] = defaultdict(dict)
    for link in kit.links:
        if (
            link.kind != "payment_invoice"
            or link.left_id not in payments
            or link.right_id not in invoices
        ):
            continue
        assert link.right_id is not None
        payment, invoice = payments[link.left_id], invoices[link.right_id]
        if link.method not in {"number", "partial"} or payment.currency != invoice.currency:
            continue
        prior = links[payment.id].get(invoice.id)
        if prior is None or (link.method == "number", link.score) > (
            prior.method == "number",
            prior.score,
        ):
            links[payment.id][invoice.id] = link
    return links


def _supplier_advance(payment: PrimaryDoc, refs: list[_InvoiceReference]) -> bool:
    """Учитывает подтверждённую ссылку на счёт даже без слова «поставщик»."""
    purpose = confirmed(payment.purpose, payment)
    if purpose is None or purpose.evidence is None or not purpose.value:
        return False
    texts = (purpose.value, purpose.evidence.quote)
    if any(_PAYROLL_PURPOSE.search(text) for text in texts):
        return False
    return bool(refs) or all(_SUPPLIER.search(text) for text in texts)


def _purpose_number(text: str) -> str | None:
    """Берёт один явно отмеченный номер счёта к оплате в конце назначения."""
    match = _PURPOSE_INVOICE.search(text)
    if match is None or text.count("№") != 1:
        return None
    raw = match[1]
    if not any(ch.isdecimal() for ch in raw) or _DATE_OR_AMOUNT.fullmatch(raw):
        return None
    return number_key(raw)


def _invoice_refs(payment: PrimaryDoc) -> list[_InvoiceReference]:
    """Использует структурированные ссылки, при пустом списке читает назначение."""
    if not payment.refs:
        purpose = confirmed(payment.purpose, payment)
        if purpose is not None and purpose.evidence is not None and purpose.value is not None:
            number = _purpose_number(purpose.value)
            if number is not None and number == _purpose_number(purpose.evidence.quote):
                return [
                    _PurposeReference(
                        number,
                        Compared(
                            label="Назначение платежа, номер счёта",
                            value=number,
                            evidence=purpose.evidence,
                            entity_id=payment.id,
                        ),
                    )
                ]
        return []
    return [
        ref
        for ref in payment.refs
        if ref.kind == "invoice"
        and (
            field_number(ref.number, payment) is not None
            or confirmed(ref.doc_date, payment) is not None
        )
    ]


def _matches(ref: _InvoiceReference, payment: PrimaryDoc, invoice: PrimaryDoc) -> bool:
    """Сравнивает структурированные реквизиты или подтверждённый номер назначения."""
    if isinstance(ref, DocRef):
        return same_requisites(ref, payment, invoice)
    return field_number(invoice.number, invoice) == ref.number


def _confirms_payment(
    link: Link,
    outgoing: dict[str, Link],
    payment: PrimaryDoc,
    refs: list[_InvoiceReference],
    invoices: dict[str, PrimaryDoc],
) -> bool:
    """Принимает точную связь, согласованную с реквизитами и однозначным счётом."""
    if link.method != "number" or len(outgoing) != 1 or link.right_id is None:
        return False
    target = invoices[link.right_id]
    # Сопоставление 5.1 читает значение назначения. Цитата может содержать другой номер.
    number = _purpose_number(payment.purpose.value or "")
    if number is not None:
        source = confirmed(payment.purpose, payment)
        if (
            source is None
            or source.evidence is None
            or _purpose_number(source.evidence.quote) != number
            or field_number(target.number, target) != number
        ):
            return False
    if not all(_matches(ref, payment, target) for ref in refs):
        return False
    if payment.payment_kind == "advance" or any(isinstance(ref, _PurposeReference) for ref in refs):
        return (
            bool(refs)
            and sum(all(_matches(ref, payment, doc) for ref in refs) for doc in invoices.values())
            == 1
        )
    return True


def _compatible_currency(payment: PrimaryDoc, invoice: PrimaryDoc) -> bool:
    """Без явной ссылки разные известные валюты исключают платёж из кандидатов."""
    left, right = payment.currency.strip().upper(), invoice.currency.strip().upper()
    return left == right or left in {"", "XXX"} or right in {"", "XXX"}


def _guarantees(kit: Kit, invoices: dict[str, PrimaryDoc], params: RuleParams) -> set[str]:
    """Принимает документ-замену только для счёта с однозначными реквизитами."""
    kinds = params.get("payment_substitutes", ["letter"])
    if not isinstance(kinds, list) or not all(
        isinstance(x, str) and x in get_args(PrimaryKind) for x in kinds
    ):
        raise ValueError(
            f"{_ID}: payment_substitutes должен быть списком видов первичных документов"
        )
    covered = set()
    for doc in kit.primary_docs:
        if doc.kind not in kinds:
            continue
        for ref in doc.refs:
            matched = [
                invoice.id for invoice in invoices.values() if same_requisites(ref, doc, invoice)
            ]
            if len(matched) == 1:
                covered.add(matched[0])
    return covered


def _reference_side(ref: _InvoiceReference, owner: Entity, label: str) -> Compared | None:
    """Выбирает цитату структурированного реквизита или исходного назначения."""
    if isinstance(ref, _PurposeReference):
        return ref.side
    if number := confirmed(ref.number, owner):
        return comparison(f"{label}, номер счёта", number, ref.id)
    if issued := confirmed(ref.doc_date, owner):
        return comparison(f"{label}, дата счёта", issued, ref.id)
    return None


def _named_invoices(kit: Kit, invoices: dict[str, PrimaryDoc]) -> dict[str, tuple[Compared, float]]:
    """Отбирает счета, на которые ФО содержит подтверждённую связь."""
    result = {}
    links = primary_targets(kit)
    for row in sorted(kit.fin_rows, key=lambda row: row.id):
        for ref in row.doc_refs:
            candidates = links.get(ref.id, {})
            if len(candidates) != 1:
                continue
            [(doc_id, link)] = candidates.items()
            invoice = invoices.get(doc_id)
            if (
                invoice is not None
                and link.method == "number"
                and same_requisites(ref, row, invoice)
                and (side := _reference_side(ref, row, "Ссылка ФО")) is not None
            ):
                result.setdefault(doc_id, (side, link.score))
    return result


def _invoiced(
    kit: Kit, payment: PrimaryDoc, ref: _InvoiceReference, invoices: list[PrimaryDoc]
) -> Finding | None:
    """Отличает отсутствующий счёт от конфликта реквизитов и неполного поиска."""
    side = _reference_side(ref, payment, "Назначение платежа")
    if side is None:
        return None
    exact = [doc for doc in invoices if _matches(ref, payment, doc)]
    if len(exact) == 1:
        return None
    number = field_number(ref.number, payment) if isinstance(ref, DocRef) else ref.number
    by_number = [
        doc for doc in invoices if number is not None and field_number(doc.number, doc) == number
    ]
    issued = confirmed(ref.doc_date, payment) if isinstance(ref, DocRef) else None
    if len(by_number) == 1 and isinstance(ref, DocRef) and issued is not None:
        [doc] = by_number
        date = confirmed(doc.doc_date, doc)
        if date is not None and issued.value != date.value:
            return Finding(
                check_id=_ID,
                message="Дата счёта в назначении платежа отличается от даты счёта.",
                compared=[
                    comparison("Дата счёта в платёжке", issued, ref.id),
                    comparison("Дата приложенного счёта", date, doc.id),
                ],
                confidence=1,
                severity="medium",
            )
    incomplete = incomplete_primary(kit) or any(
        field_number(doc.number, doc) is None for doc in invoices
    )
    ambiguous = bool(exact or by_number) or number is None
    if ambiguous:
        message = "Реквизиты счёта из платёжного поручения требуют ручной сверки."
    else:
        message = "Счёт, названный в платёжном поручении, не найден."
    if incomplete:
        message += " Первичка прочитана не полностью."
    return Finding(
        check_id=_ID,
        message=message,
        compared=[side, missing_side(primary_area(kit))],
        confidence=1,
        bucket="manual" if incomplete or ambiguous else None,
    )
