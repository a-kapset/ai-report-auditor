"""Связывает платёжку со счётом по подтверждённым реквизитам получателя."""

from decimal import Decimal

import pytest

from auditor import match
from auditor.models import ParsedDocument, PrimaryDoc, PrimaryKind
from tests.factories import absent, found, make_parsed_doc, quoted, ungrounded
from tests.match.test_primary import kit_with_refs


def payment_document(
    label: str,
    *,
    kind: PrimaryKind = "invoice",
    number: str = "A-007",
    inn: str | None = "0000000001",
    amount: str = "150.00",
    currency: str = "RUB",
    purpose: str | None = None,
) -> tuple[ParsedDocument, PrimaryDoc]:
    """Формирует документ с отдельными строками оснований суммы и реквизитов."""
    doc = make_parsed_doc(
        [label, number, inn or "Без ИНН", amount, purpose or "Без назначения"], name=f"{label}.pdf"
    )
    return doc, PrimaryDoc(
        id=f"primary:{doc.doc_id}:1",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(doc, label),
        kind=kind,
        number=quoted(doc, number, number),
        doc_date=absent(),
        amount=quoted(doc, Decimal(amount), amount),
        currency=currency,
        counterparty=absent(),
        inn=quoted(doc, inn, inn) if inn is not None else absent(),
        periods=[],
        purpose=quoted(doc, purpose, purpose) if purpose is not None else absent(),
        payment_kind="supplier" if kind == "payment_order" else None,
        refs=[],
    )


def test_exact_payment_prefers_the_referenced_invoice_in_any_order() -> None:
    """Одинаковая сумма другого счёта не перебивает номер из назначения."""
    payment = payment_document("Платёжка", kind="payment_order", purpose="Оплата по счёту № А-007")
    invoice = payment_document("Счёт")
    other = payment_document("Другой счёт", number="A-008")
    for documents in ((payment, invoice, other), (other, invoice, payment)):
        [link] = match.link(kit_with_refs([], *documents))
        assert (link.kind, link.left_id, link.right_id, link.method, link.score) == (
            "payment_invoice",
            payment[1].id,
            invoice[1].id,
            "number",
            1,
        )


def test_only_equal_amount_creates_a_less_confident_payment_link() -> None:
    """Единственная сумма в той же валюте даёт частичную связь."""
    payment = payment_document("Платёжка", kind="payment_order", inn=None, number="15")
    invoice = payment_document("Счёт", inn=None)
    [link] = match.link(kit_with_refs([], payment, invoice))
    assert (link.kind, link.left_id, link.right_id, link.method) == (
        "payment_invoice",
        payment[1].id,
        invoice[1].id,
        "partial",
    )
    assert 0 < link.score < 1


@pytest.mark.parametrize(
    "case",
    [
        "amount",
        "currency",
        "inn",
        "number",
        "ambiguous",
        "ungrounded",
        "foreign",
        "offer",
        "multiple",
    ],
)
def test_payment_does_not_link_on_conflict_or_ambiguity(case: str) -> None:
    """Противоречия, чужие основания суммы и нескольких получателей не разрешает сумма."""
    purpose = "Оплата по счёту № A-007"
    if case == "multiple":
        purpose += " и по счёту № A-008"
    payment = payment_document("Платёжка", kind="payment_order", purpose=purpose)
    invoice = payment_document(
        "Счёт",
        kind="offer" if case == "offer" else "invoice",
        amount="150.01" if case == "amount" else "150.00",
        currency="CNY" if case == "currency" else "RUB",
        inn="0000000002" if case == "inn" else "0000000001",
        number="A-008" if case == "number" else "A-007",
    )
    extra = []
    if case == "ambiguous":
        payment[1].purpose = absent()
        extra.append(payment_document("Другой счёт", number="A-008"))
    elif case == "ungrounded":
        payment[1].amount = ungrounded("150.00", Decimal("150.00"))
    elif case == "foreign":
        assert payment[1].amount.evidence is not None
        payment[1].amount.evidence.doc_id = invoice[0].doc_id
    assert match.link(kit_with_refs([], payment, invoice, *extra)) == []


@pytest.mark.parametrize(
    "purpose",
    [
        "Оплата по счёту№А-008",
        "По счёту на оплату№ A-008",
        "По сч. №A-008",
        "Оплата по счету № А-007, № А-008",
        "По счетам № А-007 и № А-008",
        "По счёту № A-007 и A-008",
        "По счетам №№ А-007, А-008",
        "По счету № A-007 от 12.05.2026, № A-008 от 14.05.2026",
    ],
)
def test_conflicting_or_multiple_invoice_references_block_amount_fallback(purpose: str) -> None:
    """Явный другой счёт или список счетов исключает даже частичную связь."""
    payment = payment_document("Платёжка", kind="payment_order", purpose=purpose)
    assert match.link(kit_with_refs([], payment, payment_document("Счёт"))) == []


@pytest.mark.parametrize(
    "purpose",
    [
        "По счёту№А-007 от 01.01.2026",
        "По сч. №А-007",
        "Оплата по счёту на оплату № A-007, в т. ч. НДС 20%",
        "Оплата по счёту № А-007, 20% НДС",
        "По счету №A-007 и договору №123",
        "По счёту № A-007, 150,00 руб.",
        "По счёту № A-007, 150.00 RUB",
        "По счёту № A-007, 150 ₽",
    ],
)
def test_invoice_number_is_distinct_from_other_payment_details(purpose: str) -> None:
    """Номер в разных форматах подтверждает связь независимо от дат и реквизитов."""
    payment = payment_document("Платёжка", kind="payment_order", purpose=purpose)
    [link] = match.link(kit_with_refs([], payment, payment_document("Счёт")))
    assert (link.kind, link.method, link.score) == ("payment_invoice", "number", 1)


@pytest.mark.parametrize("category", ["tax", "salary", "contributions"])
def test_non_invoice_payment_cannot_match_supplier_by_amount(category: str) -> None:
    """Равная сумма не связывает налог, зарплату или взносы со счётом поставщика."""
    doc, payment = payment_document("Платёжка", kind="payment_order", inn=None)
    payment = payment.model_copy(update={"payment_kind": category})
    assert match.link(kit_with_refs([], (doc, payment), payment_document("Счёт"))) == []
