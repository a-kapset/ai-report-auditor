"""Связывает платёжные поручения с подтверждёнными счетами."""

import re
from collections import defaultdict
from decimal import Decimal

from auditor.match._fields import canonical_number, grounded_value
from auditor.models import Kit, Link, PrimaryDoc
from auditor.normalize import normalize_number

_INVOICE_NUMBER = r"(?:№{1,2}\s*)?([\w/-]+(?:\.[\w/-]+)*)"
_INVOICE_IN_PURPOSE = re.compile(
    r"\b(?:сч[её]т(?:а|у|е|ом|ам|ов|ами|ах)?\b|сч\.)\s*"
    r"(?:на\s+оплату\b\s*)?" + _INVOICE_NUMBER,
    re.IGNORECASE,
)
_NEXT_INVOICE = re.compile(
    r"(?:\s+от\s+\d{1,2}[./-]\d{1,2}[./-]\d{2,4})?"
    r"\s*(?:[,;]\s*(?:и\s+)?|и\s+)" + _INVOICE_NUMBER,
    re.IGNORECASE,
)
_AMOUNT_SUFFIX = re.compile(
    r"(?:,\d{2})?\s*(?:%|₽|руб\b|рубл\w*\b|RUB\b|CNY\b|USD\b|EUR\b)", re.IGNORECASE
)


def link_payments(kit: Kit) -> list[Link]:
    """Подбирает счёт в той же валюте с точной суммой и без конфликтов реквизитов."""
    invoices: dict[tuple[str, Decimal], list[PrimaryDoc]] = defaultdict(list)
    for doc in kit.primary_docs:
        if doc.kind == "invoice" and (amount := _amount(doc)) is not None:
            invoices[doc.currency, amount].append(doc)

    links = []
    for payment in kit.primary_docs:
        if payment.kind != "payment_order" or (amount := _amount(payment)) is None:
            continue
        if payment.payment_kind in {"salary", "tax", "contributions"}:
            continue
        if link := _choose_invoice(payment, invoices.get((payment.currency, amount), [])):
            links.append(link)
    return links


def _amount(doc: PrimaryDoc) -> Decimal | None:
    """Возвращает подтверждённую конечную положительную сумму."""
    value = grounded_value(doc.amount, doc)
    return value if value is not None and value.is_finite() and value > 0 else None


def _numbers_in_purpose(payment: PrimaryDoc) -> set[str]:
    """Читает номера счетов из подтверждённого назначения платежа."""
    purpose = grounded_value(payment.purpose, payment) or ""
    numbers: set[str] = set()
    for first in _INVOICE_IN_PURPOSE.finditer(purpose):
        current: re.Match[str] | None = first
        while current is not None:
            number = current[1]
            if not any(char.isdecimal() for char in number):
                break
            if current is not first and _AMOUNT_SUFFIX.match(purpose, current.end()):
                break
            numbers.add(normalize_number(number))
            current = _NEXT_INVOICE.match(purpose, current.end())
    return numbers


def _choose_invoice(payment: PrimaryDoc, candidates: list[PrimaryDoc]) -> Link | None:
    """Отдаёт приоритет полной связи, при равенстве кандидатов оставляет отказ."""
    numbers = _numbers_in_purpose(payment)
    if len(numbers) > 1:
        return None
    inn = grounded_value(payment.inn, payment) or None
    confirmed = []
    compatible = []
    for invoice in candidates:
        other_inn = grounded_value(invoice.inn, invoice) or None
        number = canonical_number(invoice.number, invoice)
        if inn is not None and other_inn is not None and inn != other_inn:
            continue
        if numbers and number is not None and number not in numbers:
            continue
        compatible.append(invoice.id)
        if inn is not None and inn == other_inn and number in numbers:
            confirmed.append(invoice.id)
    selected = confirmed or compatible
    if len(selected) != 1:
        return None
    return Link(
        kind="payment_invoice",
        left_id=payment.id,
        right_id=selected[0],
        method="number" if confirmed else "partial",
        score=1 if confirmed else 0.5,
    )
