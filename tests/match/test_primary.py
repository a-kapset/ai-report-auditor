from datetime import date
from itertools import permutations

import pytest

from auditor import match
from auditor.models import (
    DocRef,
    FinTableRow,
    Kit,
    KitMeta,
    ParsedDocument,
    PrimaryDoc,
    PrimaryKind,
    Sourced,
    kit_id_for,
)
from tests.factories import absent, found, grounded, make_kit, make_parsed_doc, quoted, ungrounded

NUMBER = "A007"
ISSUE_DATE = date(2026, 6, 3)
OTHER_DATE = date(2026, 6, 4)
GROUNDED_NUMBER = grounded(NUMBER)
GROUNDED_DATE = grounded(ISSUE_DATE, "03.06.2026")


def bind[T](doc: ParsedDocument, field: Sourced[T]) -> Sourced[T]:
    if field.status == "grounded":
        assert field.raw is not None
        return quoted(doc, field.value, field.raw)
    return field


def primary(
    name: str,
    *,
    kind: PrimaryKind = "invoice",
    number: Sourced[str] = GROUNDED_NUMBER,
    issued: Sourced[date] = GROUNDED_DATE,
) -> tuple[ParsedDocument, PrimaryDoc]:
    title = "Документ от учебного поставщика"
    doc = make_parsed_doc(
        [
            title,
            *(field.raw for field in (number, issued) if field.status == "grounded" and field.raw),
        ],
        name=f"{name}.pdf",
    )
    return doc, PrimaryDoc(
        id=f"primary:{doc.doc_id}:1",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(doc, title),
        kind=kind,
        number=bind(doc, number),
        doc_date=bind(doc, issued),
        amount=absent(),
        counterparty=absent(),
        inn=absent(),
        periods=[],
        purpose=absent(),
        payment_kind=None,
        refs=[],
    )


def reference(
    ref_id: str = "ref:1",
    *,
    kind: PrimaryKind | None = "invoice",
    number: Sourced[str] = GROUNDED_NUMBER,
    issued: Sourced[date] = GROUNDED_DATE,
) -> DocRef:
    return DocRef(id=ref_id, kind=kind, number=number, doc_date=issued)


def kit_with_refs(refs: list[DocRef], *candidates: tuple[ParsedDocument, PrimaryDoc]) -> Kit:
    title = "Строка финансовой таблицы"
    fin = make_parsed_doc(
        [
            title,
            *(
                field.raw
                for ref in refs
                for field in (ref.number, ref.doc_date)
                if field.status == "grounded" and field.raw
            ),
        ],
        name="finance.pdf",
    )
    row = FinTableRow(
        id=f"fin_row:{fin.doc_id}:1",
        doc_id=fin.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(fin, title),
        number=absent(),
        name=absent(),
        unit=absent(),
        qty_plan=absent(),
        qty_fact=absent(),
        plan_amount=absent(),
        fact_amount=absent(),
        accepted_amount=absent(),
        doc_refs=[
            ref.model_copy(
                update={"number": bind(fin, ref.number), "doc_date": bind(fin, ref.doc_date)}
            )
            for ref in refs
        ],
        pages=[],
        pages_raw=absent(),
    )
    documents = [fin, *(doc for doc, _ in candidates)]
    return Kit(
        kit_id=kit_id_for(doc.doc_id for doc in documents),
        documents=documents,
        segments=[],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        headers=[],
        work_items=[],
        act_rows=[],
        fin_rows=[row],
        primary_docs=[candidate for _, candidate in candidates],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


def test_complete_match_with_different_raw_text():
    """Одинаковые номер и дата связываются при разном написании."""
    ref = reference(number=grounded(NUMBER, "№ A 007"), issued=grounded(ISSUE_DATE, "3 июня 2026"))
    target = primary("invoice", number=grounded("А007"))
    [result] = match.link(kit_with_refs([ref], target))

    assert result.kind == "docref_primary"
    assert result.method == "number"
    assert result.score == 1
    assert result.left_id == ref.id
    assert result.right_id == target[1].id


def test_complete_match_precedes_partial_matches_in_any_order():
    """Полное совпадение имеет приоритет при любом порядке документов."""
    ref = reference()
    exact = primary("exact")
    same_number = primary("same-number", issued=grounded(OTHER_DATE))
    same_date = primary("same-date", number=grounded("A008"))
    kit = kit_with_refs([ref], exact, same_number, same_date)

    for order in permutations(kit.primary_docs):
        shuffled = kit.model_copy(update={"primary_docs": list(order)})
        [result] = match.link(shuffled)
        assert (result.method, result.left_id, result.right_id) == ("number", ref.id, exact[1].id)


@pytest.mark.parametrize(
    ("number", "issued"),
    [(NUMBER, OTHER_DATE), ("A008", ISSUE_DATE)],
    ids=["номер", "дата"],
)
@pytest.mark.parametrize("with_other", [False, True], ids=["sole", "multiple"])
def test_one_matching_field_selects_partial_link(number: str, issued: date, with_other: bool):
    """Один совпавший реквизит выделяет частичную связь."""
    ref = reference()
    target = primary("partial", number=grounded(number), issued=grounded(issued))
    other = primary("other", number=grounded("A999"), issued=grounded(date(2026, 5, 3)))
    candidates = [other, target] if with_other else [target]
    [result] = match.link(kit_with_refs([ref], *candidates))

    assert (result.method, result.left_id, result.right_id) == ("partial", ref.id, target[1].id)
    assert result.score == 0.5


def test_sole_document_of_kind_does_not_link_when_both_fields_differ():
    """При разных номере и дате даже единственный документ этого вида остаётся без пары."""
    target = primary("other", number=grounded("A008"), issued=grounded(OTHER_DATE))

    assert match.link(kit_with_refs([reference()], target)) == []


@pytest.mark.parametrize(
    ("number", "issued"),
    [
        (absent(), grounded(ISSUE_DATE)),
        (absent(), grounded(OTHER_DATE)),
        (grounded(NUMBER), absent()),
        (ungrounded("№ A007", NUMBER), grounded(ISSUE_DATE)),
        (grounded(NUMBER), ungrounded("03.06.2026", ISSUE_DATE)),
    ],
    ids=["только-дата", "другая-дата", "только-номер", "номер-ungrounded", "дата-ungrounded"],
)
def test_single_grounded_field_links_to_sole_document_of_kind(
    number: Sourced[str], issued: Sourced[date]
):
    """При одном подтверждённом реквизите связь с единственным документом частичная."""
    ref = reference(number=number, issued=issued)
    target = primary("invoice")
    [result] = match.link(kit_with_refs([ref], primary("offer", kind="offer"), target))

    assert (result.method, result.left_id, result.right_id) == ("partial", ref.id, target[1].id)


@pytest.mark.parametrize("status", ["absent", "ungrounded"])
def test_unsupported_primary_date_prevents_complete_match(status: str):
    """Неподтверждённая дата первички исключает полное совпадение."""
    issued = absent() if status == "absent" else ungrounded("03.06.2026", ISSUE_DATE)
    target = primary("partial", issued=issued)
    [result] = match.link(kit_with_refs([reference()], target))

    assert (result.method, result.right_id) == ("partial", target[1].id)


def test_unsupported_primary_number_does_not_add_candidate():
    """Неподтверждённый номер первички не создаёт конкурирующего кандидата."""
    candidate = primary("by-date", number=grounded("A008"))
    unsupported = primary(
        "ungrounded", number=ungrounded("A007", NUMBER), issued=grounded(OTHER_DATE)
    )
    [result] = match.link(kit_with_refs([reference()], unsupported, candidate))

    assert (result.method, result.right_id) == ("partial", candidate[1].id)


@pytest.mark.parametrize("number", ["A7", "A-007", "№"])
def test_number_normalization_preserves_distinctions(number: str):
    """Различия номеров сохраняются при канонизации."""
    candidate = primary("by-date", number=grounded(number))
    [result] = match.link(kit_with_refs([reference()], candidate))

    assert (result.method, result.right_id) == ("partial", candidate[1].id)


def test_offer_reference_links_only_to_offer():
    """Ссылка на счёт-оферту связывается только с офертой."""
    ref = reference(kind="offer")
    offer = primary("offer", kind="offer", issued=grounded(OTHER_DATE))
    [result] = match.link(kit_with_refs([ref], primary("invoice"), offer))

    assert (result.method, result.right_id) == ("partial", offer[1].id)


@pytest.mark.parametrize(
    "ref",
    [
        reference(kind=None),
        reference(kind="offer"),
        reference(number=absent(), issued=absent()),
        reference(number=ungrounded("A007", NUMBER), issued=ungrounded("03.06.2026", ISSUE_DATE)),
        reference(number=ungrounded("A007", NUMBER), issued=absent()),
    ],
    ids=["вид-неизвестен", "другой-вид", "нет-реквизитов", "недоказанные-значения", "нет-даты"],
)
def test_insufficient_reference_data_gives_no_link(ref: DocRef):
    """Связь пропускается при недостатке подтверждённых реквизитов или кандидатов."""
    assert match.link(kit_with_refs([ref], primary("invoice"))) == []


@pytest.mark.parametrize(
    ("ref", "first", "second"),
    [
        (reference(), primary("first"), primary("second")),
        (
            reference(),
            primary("by-number", issued=grounded(OTHER_DATE)),
            primary("by-date", number=grounded("A008")),
        ),
        (
            reference(number=absent()),
            primary("same-date"),
            primary("other-date", issued=grounded(OTHER_DATE)),
        ),
        (
            reference(),
            primary("one", number=grounded("A008"), issued=grounded(OTHER_DATE)),
            primary("two", number=grounded("A009"), issued=grounded(OTHER_DATE)),
        ),
    ],
    ids=["два-полных", "два-частичных", "у-ссылки-только-дата", "нет-совпадений"],
)
def test_ambiguous_reference_has_no_match_in_any_order(
    ref: DocRef, first: tuple[ParsedDocument, PrimaryDoc], second: tuple[ParsedDocument, PrimaryDoc]
):
    """При любом порядке кандидатов неоднозначная ссылка остаётся без пары."""
    for ordered in ((first, second), (second, first)):
        assert match.link(kit_with_refs([ref], *ordered)) == []


def test_factory_kit_references_link_to_primary_document_ids():
    """Ссылки фабричного комплекта получают идентификаторы соответствующей первички."""
    kit = make_kit()
    expected = [link for link in kit.links if link.kind == "docref_primary"]
    kit.links = []
    snapshot = kit.model_dump()

    assert [link for link in match.link(kit) if link.kind == "docref_primary"] == expected
    assert kit.model_dump() == snapshot


def test_missing_references_or_primary_documents_give_no_links():
    """Для связи нужны ссылки и первичные документы."""
    assert match.link(kit_with_refs([reference()])) == []
    assert match.link(kit_with_refs([], primary("invoice"))) == []


@pytest.mark.parametrize("source", ["other-document", "other-page"])
@pytest.mark.parametrize("side", ["ref", "primary"])
@pytest.mark.parametrize("field", ["number", "doc_date"])
def test_foreign_evidence_prevents_complete_match(source: str, side: str, field: str):
    """Цитата из другого документа или вне страниц сущности исключает полное совпадение."""
    if source == "other-document":
        kit = kit_with_refs([reference()], primary("invoice"))
    else:
        # В одном PDF финансовая таблица на странице 1, платёжка на странице 2.
        kit = make_kit()
    kit.links = []
    ref = kit.fin_rows[0].doc_refs[0]
    target = next(doc for doc in kit.primary_docs if doc.kind == ref.kind)
    owner, other = (ref, target) if side == "ref" else (target, ref)
    if field == "number":
        owner.number = other.number
    else:
        owner.doc_date = other.doc_date

    [result] = [
        link for link in match.link(kit) if link.kind == "docref_primary" and link.left_id == ref.id
    ]
    assert result.right_id == target.id
    assert result.method == "partial"
