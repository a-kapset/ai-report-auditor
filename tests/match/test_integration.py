"""Совмещает все виды связей через публичный вызов сопоставления."""

from auditor import match
from auditor.models import kit_id_for
from tests.factories import make_kit
from tests.match.test_payment_invoice import payment_document


def test_links_have_real_ends_and_are_stable_under_input_permutation() -> None:
    """Все пять видов связей сохраняют реальные стороны и не меняют комплект."""
    kit = make_kit()
    payment = payment_document("Платёжка", kind="payment_order", purpose="Оплата по счёту № A-007")
    invoice = payment_document("Счёт поставщика")
    for doc, entity in (payment, invoice):
        kit.documents.append(doc)
        kit.primary_docs.append(entity)
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.links.clear()
    ends = {
        entity.id
        for entity in [
            *kit.work_items,
            *kit.act_rows,
            *kit.fin_rows,
            *kit.primary_docs,
            *kit.sections,
        ]
    } | {ref.id for row in kit.fin_rows for ref in row.doc_refs}
    snapshot = kit.model_dump()
    links = match.link(kit)
    assert kit.model_dump() == snapshot
    assert {link.kind for link in links} == {
        "calc_act",
        "calc_fin",
        "docref_primary",
        "payment_invoice",
        "section_workitem",
    }
    assert all(link.left_id in ends and link.right_id in ends for link in links)
    assert len({(link.kind, link.left_id, link.right_id) for link in links}) == len(links)
    assert any(link.left_id == payment[1].id and link.right_id == invoice[1].id for link in links)
    shuffled = kit.model_copy(deep=True)
    for values in (
        shuffled.documents,
        shuffled.segments,
        shuffled.work_items,
        shuffled.act_rows,
        shuffled.fin_rows,
        shuffled.primary_docs,
        shuffled.sections,
    ):
        values.reverse()
    assert {link.model_dump_json() for link in match.link(shuffled)} == {
        link.model_dump_json() for link in links
    }
