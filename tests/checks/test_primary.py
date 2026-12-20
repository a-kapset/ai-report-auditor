"""Проверки финансовой таблицы и первички через штатный реестр."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest

from auditor import checks
from auditor.checks.registry import REGISTRY
from auditor.config import RuleConfig, load_rules
from auditor.models import (
    DocRef,
    FinTableRow,
    Kit,
    KitMeta,
    Link,
    PrimaryDoc,
    PrimaryKind,
    Segment,
    kit_id_for,
)
from tests.factories import absent, found, make_parsed_doc, quoted, rules_silent, ungrounded

B04 = "B04_primary_refs"
B05 = "B05_primary_pages"
B06 = "B06_primary_amounts"
E01 = "E01_invoice_payments"
E02 = "E02_exchange_rate"
CHECK_IDS = (B04, B05, B06, E01, E02)
ISSUED = date(2026, 4, 9)
OTHER_DATE = date(2026, 4, 10)
RULES_ON = load_rules(Path("tests/fixtures/rules_on.yaml"))


@dataclass(frozen=True)
class Ref:
    """Реквизиты учебной ссылки из ФО или первичного документа."""

    kind: PrimaryKind = "act"
    number: str | None = "A-01"
    issued: date | None = ISSUED


@dataclass(frozen=True)
class Row:
    """Подтверждённые поля учебной строки финансового отчёта."""

    refs: tuple[Ref, ...] = (Ref(),)
    fact: str | None = "100.00"
    currency: str = "RUB"
    pages: tuple[int, ...] = (3,)
    pages_text: str | None = "3"
    group: str | None = None


@dataclass(frozen=True)
class Primary:
    """Поля учебного документа первички."""

    kind: PrimaryKind = "act"
    number: str | None = "A-01"
    issued: date | None = ISSUED
    amount: str | None = "100.00"
    currency: str = "RUB"
    refs: tuple[Ref, ...] = ()
    span: int = 1
    purpose: str | None = None
    inn: str | None = None


def _ref_lines(refs: tuple[Ref, ...], label: str) -> list[str]:
    """Сохраняет вид документа и оба реквизита на исходной строке."""
    return [
        f"{label} {i} {ref.kind} {ref.number or ''} {ref.issued or ''}".strip()
        for i, ref in enumerate(refs, 1)
    ]


def primary_kit(
    rows: tuple[Row, ...] = (Row(),), documents: tuple[Primary, ...] = (Primary(),)
) -> Kit:
    """Готовит титул, таблицу и первичку с отдельными страницами и цитатами."""
    table = ["Финансовая таблица"]
    for i, row in enumerate(rows, 1):
        label = f"Строка {i} ФО"
        table.extend(
            [
                label,
                f"{label} факт {row.fact}",
                f"{label} страницы {row.pages_text}",
                f"{label} план 101.00",
                f"{label} зачёт 102.00",
            ]
        )
        table.extend(_ref_lines(row.refs, label))
    extra = [table]
    starts = []
    for i, item in enumerate(documents, 1):
        label = f"Первичный документ {i}"
        starts.append(len(extra) + 2)
        extra.append(
            [
                label,
                f"{label} № {item.number}",
                f"{label} дата {item.issued}",
                f"{label} сумма {item.amount}",
                *(text for text in (item.purpose, item.inn) if text),
                *_ref_lines(item.refs, label),
            ]
        )
        extra.extend([[f"Продолжение {i}"]] * (item.span - 1))
    pdf = make_parsed_doc(["Титульный лист"], name="synthetic-finance.pdf", extra_pages=extra)

    def make_refs(refs: tuple[Ref, ...], label: str, page: int, owner: str) -> list[DocRef]:
        result = []
        for i, (ref, line) in enumerate(zip(refs, _ref_lines(refs, label), strict=True), 1):
            number = quoted(pdf, ref.number, line, page) if ref.number is not None else absent()
            if ref.number is not None:
                number.raw = ref.number
            result.append(
                DocRef(
                    id=f"ref:{owner}:{i}",
                    kind=ref.kind,
                    number=number,
                    doc_date=quoted(pdf, ref.issued, line, page) if ref.issued else absent(),
                )
            )
        return result

    fin = []
    for i, row in enumerate(rows, 1):
        label = f"Строка {i} ФО"
        row_id = f"fin_row:{pdf.doc_id}:{i}"
        fin.append(
            FinTableRow(
                id=row_id,
                doc_id=pdf.doc_id,
                page_from=2,
                page_to=2,
                evidence=found(pdf, label, 2),
                name=quoted(pdf, label, label, 2),
                number=quoted(pdf, str(i), label, 2),
                unit=absent(),
                qty_plan=absent(),
                qty_fact=absent(),
                plan_amount=absent(),
                fact_amount=quoted(pdf, Decimal(row.fact), f"{label} факт {row.fact}", 2)
                if row.fact is not None
                else absent(),
                accepted_amount=absent(),
                amount_group=row.group,
                currency=row.currency,
                doc_refs=make_refs(row.refs, label, 2, row_id),
                pages=list(row.pages),
                pages_raw=quoted(pdf, row.pages_text, f"{label} страницы {row.pages_text}", 2)
                if row.pages_text is not None
                else absent(),
            )
        )
    primary = []
    segments = [
        Segment(doc_id=pdf.doc_id, kind=kind, primary_kind=None, page_from=p, page_to=p)
        for p, kind in ((1, "fin_title"), (2, "fin_table"))
    ]
    for i, (item, start) in enumerate(zip(documents, starts, strict=True), 1):
        label = f"Первичный документ {i}"
        doc_id = f"primary:{pdf.doc_id}:{i}"
        end = start + item.span - 1
        number = (
            quoted(pdf, item.number, f"{label} № {item.number}", start) if item.number else absent()
        )
        if item.number:
            number.raw = item.number
        primary.append(
            PrimaryDoc(
                id=doc_id,
                doc_id=pdf.doc_id,
                page_from=start,
                page_to=end,
                evidence=found(pdf, label, start),
                kind=item.kind,
                number=number,
                doc_date=quoted(pdf, item.issued, f"{label} дата {item.issued}", start)
                if item.issued
                else absent(),
                amount=quoted(pdf, Decimal(item.amount), f"{label} сумма {item.amount}", start)
                if item.amount is not None
                else absent(),
                currency=item.currency,
                counterparty=absent(),
                inn=quoted(pdf, item.inn, item.inn, start) if item.inn else absent(),
                periods=[],
                purpose=quoted(pdf, item.purpose, item.purpose, start)
                if item.purpose
                else absent(),
                payment_kind="supplier" if item.kind == "payment_order" else None,
                refs=make_refs(item.refs, label, start, doc_id),
            )
        )
        segments.append(
            Segment(
                doc_id=pdf.doc_id,
                kind="primary",
                primary_kind=item.kind,
                page_from=start,
                page_to=end,
            )
        )
    return Kit(
        kit_id=kit_id_for([pdf.doc_id]),
        documents=[pdf],
        segments=segments,
        meta=KitMeta(period=absent(), regulation_edition="new", event_window=None),
        headers=[],
        work_items=[],
        act_rows=[],
        fin_rows=fin,
        primary_docs=primary,
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


def tie(kit: Kit, doc: int = 0, *, row: int = 0, ref: int = 0, partial: bool = False) -> None:
    """Добавляет направленную связь по контракту 5.1."""
    kit.links.append(
        Link(
            kind="docref_primary",
            left_id=kit.fin_rows[row].doc_refs[ref].id,
            right_id=kit.primary_docs[doc].id,
            method="partial" if partial else "number",
            score=0.5 if partial else 1,
        )
    )


def evaluate(kit: Kit, check_id: str, **params: Any) -> checks.CheckResult:
    """Включает только выбранное правило в копии штатной конфигурации."""
    rules = RULES_ON.model_copy(deep=True)
    selected = rules.checks.get(check_id, RuleConfig(mode="on", severity="medium"))
    selected.params.update(params)
    rules.checks = {rule: RuleConfig(mode="off") for rule in REGISTRY}
    rules.checks[check_id] = selected
    return checks.run(kit, rules)


def test_b04_exact_reference_and_offer_have_no_finding() -> None:
    """Точные реквизиты подтверждают акт и счёт-оферту своего вида."""
    kit = primary_kit(
        (Row(refs=(Ref(), Ref("offer", "K-02"))),), (Primary(), Primary("offer", "K-02"))
    )
    tie(kit)
    tie(kit, 1, ref=1)
    assert evaluate(kit, B04).findings == []


@pytest.mark.parametrize("severity", [None, "low"])
def test_b04_missing_document_uses_specific_severity(severity: str | None) -> None:
    """Отсутствие подтверждённой первички имеет отдельную критичность."""
    kit = primary_kit(documents=())
    params = {"severity_not_found": severity} if severity else {}
    [finding] = evaluate(kit, B04, **params).findings
    assert finding.bucket == "findings" and finding.severity == (severity or "high")
    assert "не найден" in finding.message
    ref = kit.fin_rows[0].doc_refs[0]
    assert finding.compared[0].entity_id == ref.id
    assert finding.compared[0].evidence == ref.number.evidence
    assert finding.compared[-1].value is None


@pytest.mark.parametrize("legacy_link", [False, True])
@pytest.mark.parametrize("severity", ["high", "low"])
def test_b04_no_matching_requisites_means_missing(legacy_link: bool, severity: str) -> None:
    """Чужой документ не заменяет названный в ФО даже при старой связи с оценкой 0."""
    kit = primary_kit(documents=(Primary(number="A-02", issued=OTHER_DATE),))
    if legacy_link:
        tie(kit, partial=True)
        kit.links[0].score = 0
    missing, unmentioned = evaluate(kit, B04, severity_not_found=severity).findings
    assert missing.bucket == "findings" and missing.severity == severity
    assert "не найден" in missing.message
    assert missing.compared[0].entity_id == kit.fin_rows[0].doc_refs[0].id
    assert missing.compared[-1].value is None
    assert unmentioned.bucket == "manual" and "не упомянут" in unmentioned.message
    assert unmentioned.compared[0].entity_id == kit.primary_docs[0].id


def test_b04_other_reference_can_name_the_only_attachment() -> None:
    """Наличие связи другой ссылки не скрывает отсутствующий документ."""
    kit = primary_kit((Row(refs=(Ref(), Ref(number="A-02", issued=OTHER_DATE))),))
    tie(kit)
    [missing] = evaluate(kit, B04).findings
    assert missing.bucket == "findings" and missing.severity == "high"
    assert missing.compared[0].entity_id == kit.fin_rows[0].doc_refs[1].id


@pytest.mark.parametrize("unreadable", [False, True])
def test_b04_missing_fields_or_unreadable_pages_keep_search_uncertain(unreadable: bool) -> None:
    """Неясные реквизиты и неполное чтение исключают категоричное отсутствие."""
    kit = primary_kit(documents=(Primary(number="A-02", issued=OTHER_DATE),))
    if unreadable:
        kit.documents[0].pages[2].readable = False
    else:
        kit.fin_rows[0].doc_refs[0].number = absent()
    [review] = evaluate(kit, B04).findings
    assert review.bucket == "manual" and review.severity == "medium"


def test_b04_canonical_number_without_other_difference_is_accepted() -> None:
    """При одинаковом каноническом номере и дате нет записи ни в одном списке."""
    kit = primary_kit((Row(refs=(Ref(number="А-01"),)),))
    tie(kit)
    assert evaluate(kit, B04).findings == []


def test_b04_canonical_number_does_not_hide_a_date_conflict() -> None:
    """Разные даты дают обе цитаты, различия написания номера не дублируются."""
    kit = primary_kit((Row(refs=(Ref(number="А-01", issued=OTHER_DATE),)),))
    tie(kit, partial=True)
    [finding] = evaluate(kit, B04).findings
    ref, doc = kit.fin_rows[0].doc_refs[0], kit.primary_docs[0]
    assert [side.entity_id for side in finding.compared] == [ref.id, doc.id]
    assert [side.evidence for side in finding.compared] == [
        ref.doc_date.evidence,
        doc.doc_date.evidence,
    ]
    assert finding.severity == "medium" and finding.confidence == 0.5


def test_b04_document_titles_are_not_part_of_written_numbers() -> None:
    """Название документа перед знаком номера не меняет написание самого номера."""
    kit = primary_kit((Row(refs=(Ref("payment_order", "41"),)),), (Primary("payment_order", "41"),))
    kit.fin_rows[0].doc_refs[0].number.raw = "п/п № 41"
    kit.primary_docs[0].number.raw = "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 41"
    tie(kit)
    assert evaluate(kit, B04).findings == []


@pytest.mark.parametrize("cause", ["unknown_primary", "unreadable", "ambiguity"])
def test_b04_incomplete_search_is_manual(cause: str) -> None:
    """Пропуск связей и неопределённость не дают категоричного отсутствия."""
    items = {
        "unknown_primary": (Primary("other"),),
        "unreadable": (Primary("other"),),
        "ambiguity": (Primary(), Primary()),
    }[cause]
    kit = primary_kit(documents=items)
    if cause == "unreadable":
        kit.documents[0].pages[2].readable = False
        kit.primary_docs.clear()
    [finding] = evaluate(kit, B04).findings
    assert finding.bucket == "manual" and finding.severity == "medium"


def test_b04_link_with_missing_requisite_is_manual_and_not_duplicated() -> None:
    """Повтор ссылки с непроверенным реквизитом даёт одну ручную запись."""
    kit = primary_kit((Row(refs=(Ref(), Ref())),), (Primary(number=None),))
    tie(kit, partial=True)
    tie(kit, ref=1, partial=True)
    [finding] = evaluate(kit, B04).findings
    assert finding.bucket == "manual" and "реквизит" in finding.message.lower()


def test_b04_unmentioned_primary_is_manual_and_uses_own_evidence() -> None:
    """Неупомянутая первичка просит ручной сверки по цитате документа."""
    kit = primary_kit((Row(refs=()),), (Primary(), Primary("fx_rate", "F-5")))
    [finding] = evaluate(kit, B04).findings
    assert finding.bucket == "manual"
    assert finding.compared[0].entity_id == kit.primary_docs[0].id
    assert finding.compared[0].evidence == kit.primary_docs[0].number.evidence


def test_b04_ungrounded_or_foreign_reference_is_not_evidence_of_missing_document() -> None:
    """Недостоверные реквизиты не дают записи об отсутствии документа."""
    kit = primary_kit(documents=())
    ref = kit.fin_rows[0].doc_refs[0]
    ref.number = ungrounded("A-01", "A-01")
    assert ref.doc_date.evidence is not None
    ref.doc_date.evidence.page = 1
    assert evaluate(kit, B04).findings == []


@pytest.mark.parametrize(("pages", "text"), [((3,), "3"), ((3, 4, 5), "3–5")])
def test_b05_group_start_and_complete_range_are_valid(pages: tuple[int, ...], text: str) -> None:
    """Одна страница указывает начало группы, диапазон охватывает оба документа."""
    kit = primary_kit(
        (Row(refs=(Ref(), Ref(number="A-02")), pages=pages, pages_text=text),),
        (Primary(span=2), Primary(number="A-02")),
    )
    tie(kit)
    tie(kit, 1, ref=1)
    assert evaluate(kit, B05).findings == []


@pytest.mark.parametrize(
    ("pages", "text"),
    [
        ((4,), "4"),
        ((3, 4), "3–4"),
        ((2, 3, 4, 5), "2–5"),
        ((1, 2, 3, 4, 5), "1–5"),
    ],
)
def test_b05_shift_or_range_outside_primary_is_reported(pages: tuple[int, ...], text: str) -> None:
    """Проверяются смещение, неполный охват, попадание на титул и таблицу."""
    kit = primary_kit((Row(pages=pages, pages_text=text),), (Primary(span=3),))
    tie(kit)
    [finding] = evaluate(kit, B05).findings
    assert finding.bucket == "findings"
    row, doc = kit.fin_rows[0], kit.primary_docs[0]
    assert [(side.entity_id, side.evidence) for side in finding.compared] == [
        (row.id, row.pages_raw.evidence),
        (doc.id, doc.evidence),
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_b05_start_of_second_document_is_not_group_start(reverse: bool) -> None:
    """Если документы начинаются на 3 и 5, ссылка на 5 пропускает первый документ."""
    kit = primary_kit(
        (Row(refs=(Ref(), Ref(number="A-02")), pages=(5,), pages_text="5"),),
        (Primary(span=2), Primary(number="A-02")),
    )
    tie(kit)
    tie(kit, 1, ref=1)
    if reverse:
        kit.fin_rows[0].doc_refs.reverse()
        kit.primary_docs.reverse()
    [finding] = evaluate(kit, B05).findings
    assert finding.bucket == "findings" and "3" in finding.message


def test_b05_range_includes_table_even_if_one_attachment_is_missing() -> None:
    """Попадание самой таблицы в диапазон видно при одной неподтверждённой ссылке."""
    spec = Row(refs=(Ref(), Ref(number="K-2", issued=OTHER_DATE)), pages=(2, 3), pages_text="2–3")
    kit = primary_kit((spec,))
    tie(kit)
    [finding] = evaluate(kit, B05).findings
    assert "таблиц" in finding.message
    assert finding.compared[0].evidence == kit.fin_rows[0].pages_raw.evidence


def test_b05_multivolume_report_routes_page_error_to_manual() -> None:
    """Сквозная пагинация нескольких томов требует ручной проверки."""
    kit = primary_kit((Row(pages=(4,), pages_text="4"),))
    extra = make_parsed_doc(["Титул второго тома"], name="synthetic-second-volume.pdf")
    kit.documents.append(extra)
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.segments.append(
        Segment(doc_id=extra.doc_id, kind="fin_title", primary_kind=None, page_from=1, page_to=1)
    )
    tie(kit)
    [finding] = evaluate(kit, B05).findings
    assert finding.bucket == "manual"


def test_b05_another_file_page_is_distinct_from_finance_page() -> None:
    """Одинаковые номера страниц в разных файлах не подтверждают размещение в ФО."""
    kit = primary_kit()
    separate = make_parsed_doc(
        ["Титул приложения"],
        extra_pages=[["Раздел"], ["Акт работ № A-01 от 09.04.2026"]],
        name="synthetic-attachment.pdf",
    )
    item = kit.primary_docs[0]
    item.doc_id = separate.doc_id
    item.id = f"primary:{separate.doc_id}:1"
    item.evidence = found(separate, "Акт работ", 3)
    item.number = quoted(separate, "A-01", "A-01", 3)
    item.doc_date = quoted(separate, ISSUED, "09.04.2026", 3)
    item.amount = absent()
    kit.documents.append(separate)
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.segments[-1].doc_id = separate.doc_id
    tie(kit)
    [finding] = evaluate(kit, B05).findings
    assert finding.bucket == "manual" and "файл" in finding.message
    assert finding.compared[1].evidence == item.evidence


@pytest.mark.parametrize(
    "issue", ["missing_link", "partial", "foreign", "absent", "incomplete_group"]
)
def test_b05_unconfirmed_page_reference_or_target_is_skipped(issue: str) -> None:
    """Без подтверждённых страниц и документов нельзя объявить смещение."""
    spec = Row(
        refs=(Ref(), Ref(number="A-02")) if issue == "incomplete_group" else (Ref(),),
        pages=(1,),
        pages_text=None if issue == "absent" else "1",
    )
    kit = primary_kit((spec,))
    if issue != "missing_link":
        tie(kit, partial=issue == "partial")
    if issue == "foreign":
        evidence = kit.fin_rows[0].pages_raw.evidence
        assert evidence is not None
        evidence.page = 1
    assert evaluate(kit, B05).findings == []


def test_b05_stale_full_link_does_not_prove_page_error() -> None:
    """Связь без подтверждённого реквизита не даёт проверить границы приложения."""
    kit = primary_kit((Row(pages=(4,), pages_text="4"),))
    tie(kit)
    kit.fin_rows[0].doc_refs[0].number = ungrounded("A-01", "A-01")
    assert evaluate(kit, B05).findings == []


@pytest.mark.parametrize(
    ("amount", "params", "expected"),
    [
        ("100", {}, 0),
        ("99.99", {}, 0),
        ("99.98", {}, 1),
        ("99.99", {"tolerance": "0.005"}, 1),
        ("99.98999999999999999999999999999", {}, 1),
    ],
)
def test_b06_exact_decimal_and_inclusive_tolerance(
    amount: str, params: dict[str, str], expected: int
) -> None:
    """Допуск применяется включительно к полной точной сумме без округления."""
    kit = primary_kit(documents=(Primary(amount=amount),))
    tie(kit)
    result = evaluate(kit, B06, **params)
    assert len(result.findings) == expected
    if result.findings:
        [finding] = result.findings
        row, doc = kit.fin_rows[0], kit.primary_docs[0]
        assert [side.entity_id for side in finding.compared] == [row.id, doc.id]
        assert [side.evidence for side in finding.compared] == [
            row.fact_amount.evidence,
            doc.amount.evidence,
        ]


def test_b06_distinct_documents_with_same_amount_and_repeated_ref() -> None:
    """Разные документы суммируются, повтор ссылки на тот же документ не удваивает сумму."""
    spec = Row(refs=(Ref(), Ref(), Ref(number="A-02")), fact="81.00")
    kit = primary_kit((spec,), (Primary(amount="40.00"), Primary(number="A-02", amount="40.00")))
    tie(kit)
    tie(kit, ref=1)
    tie(kit, 1, ref=2)
    [finding] = evaluate(kit, B06).findings
    assert [side.entity_id for side in finding.compared] == [
        kit.fin_rows[0].id,
        *(doc.id for doc in sorted(kit.primary_docs, key=lambda doc: doc.id)),
    ]
    assert "80,00" in finding.message


@pytest.mark.parametrize(
    "issue", ["currency", "missing_amount", "absent_fact", "partial", "foreign", "no_second_link"]
)
def test_b06_does_not_compare_incomplete_or_incomparable_totals(issue: str) -> None:
    """Неполную сумму, неподтверждённый факт и другую валюту нельзя сравнивать."""
    spec = Row(refs=(Ref(), Ref(number="A-02")), fact=None if issue == "absent_fact" else "100.00")
    kit = primary_kit(
        (spec,),
        (
            Primary(amount="30"),
            Primary(
                number="A-02",
                amount=None if issue == "missing_amount" else "40",
                currency="CNY" if issue == "currency" else "RUB",
            ),
        ),
    )
    tie(kit)
    if issue != "no_second_link":
        tie(kit, 1, ref=1, partial=issue == "partial")
    if issue == "foreign":
        ev = kit.primary_docs[1].amount.evidence
        assert ev is not None
        ev.page = kit.primary_docs[0].page_from
    assert evaluate(kit, B06).findings == []


@pytest.mark.parametrize("kind", ["invoice", "payment_order", "labor_statement"])
def test_b06_excludes_non_comparable_types(kind: PrimaryKind) -> None:
    """Счета, зарплатные платежи и суммы справки не попадают в обычную сверку B06."""
    kit = primary_kit((Row(refs=(Ref(kind),)),), (Primary(kind, amount="200"),))
    tie(kit)
    if kind == "payment_order":
        kit.primary_docs[0].payment_kind = "salary"
    assert evaluate(kit, B06).findings == []
    if kind != "invoice":
        assert evaluate(kit, B06, primary_kinds=[kind]).findings == []


def test_b06_shared_document_across_independent_rows_is_not_compared() -> None:
    """Сумма одного приложения относится сразу к нескольким отдельным строкам."""
    kit = primary_kit((Row(fact="60"), Row(fact="40")))
    tie(kit)
    tie(kit, row=1)
    assert evaluate(kit, B06).findings == []


def test_b06_plan_and_credit_do_not_replace_missing_fact() -> None:
    """Подтверждённые план и зачёт не образуют расход при отсутствии факта."""
    kit = primary_kit((Row(fact=None),))
    tie(kit)
    row = kit.fin_rows[0]
    [doc] = kit.documents
    row.plan_amount = quoted(doc, Decimal("101.00"), "Строка 1 ФО план 101.00", 2)
    row.accepted_amount = quoted(doc, Decimal("102.00"), "Строка 1 ФО зачёт 102.00", 2)
    assert evaluate(kit, B06).findings == []


def test_b06_does_not_add_different_types_for_one_expense() -> None:
    """Акт и счёт-фактура могут подтверждать один расход, их суммы не складываются."""
    kit = primary_kit(
        (Row(refs=(Ref(), Ref("vat_invoice", "T-01"))),),
        (Primary(), Primary("vat_invoice", "T-01")),
    )
    tie(kit)
    tie(kit, 1, ref=1)
    assert evaluate(kit, B06).findings == []


@pytest.mark.parametrize(("fact", "expected"), [("98", 1), ("99.99", 0), ("100", 0), ("200", 0)])
def test_b06_act_and_vat_invoice_agree_on_a_higher_amount(fact: str, expected: int) -> None:
    """Два документа по 100 подтверждают недобор до 100 без сложения в 200."""
    kit = primary_kit(
        (Row(refs=(Ref(), Ref("vat_invoice", "T-01")), fact=fact),),
        (Primary(), Primary("vat_invoice", "T-01")),
    )
    tie(kit)
    tie(kit, 1, ref=1)
    findings = evaluate(kit, B06).findings
    assert len(findings) == expected
    if findings:
        [finding] = findings
        assert "100,00" in finding.message and "200,00" not in finding.message
        assert [side.evidence for side in finding.compared] == [
            kit.fin_rows[0].fact_amount.evidence,
            *(doc.amount.evidence for doc in kit.primary_docs),
        ]


@pytest.mark.parametrize("issue", ["currency", "different", "missing", "partial"])
def test_b06_mixed_types_require_two_confirmed_equal_amounts(issue: str) -> None:
    """Разные валюты и несовпадающие либо неподтверждённые суммы не образуют общий итог."""
    other = Primary(
        "vat_invoice",
        "T-01",
        currency="USD" if issue == "currency" else "RUB",
        amount={"missing": None, "different": "110"}.get(issue, "100"),
    )
    kit = primary_kit(
        (Row(refs=(Ref(), Ref("vat_invoice", "T-01")), fact="93"),), (Primary(), other)
    )
    tie(kit)
    tie(kit, 1, ref=1, partial=issue == "partial")
    assert evaluate(kit, B06).findings == []


def test_b06_shared_fact_cell_is_counted_once_for_its_linked_documents() -> None:
    """Общая ячейка образует одну сверку двух документов с сохранением их ID."""
    kit = primary_kit(
        (Row(group="group", fact="81"), Row(group="group", fact="81", refs=(Ref(number="A-02"),))),
        (Primary(amount="40"), Primary(number="A-02", amount="40")),
    )
    first, second = kit.fin_rows
    second.fact_amount = first.fact_amount.model_copy(deep=True)
    tie(kit)
    tie(kit, 1, row=1)
    [finding] = evaluate(kit, B06).findings
    assert len(finding.compared) == 3 and "80,00" in finding.message
    assert finding.compared[0].evidence == first.fact_amount.evidence
    assert {side.entity_id for side in finding.compared[1:]} == {doc.id for doc in kit.primary_docs}


@pytest.mark.parametrize("refs", [(), (Ref("invoice", "I-02"),)])
def test_b06_shared_fact_needs_comparable_primary_for_each_row(refs: tuple[Ref, ...]) -> None:
    """Часть документов не даёт вычислить полный итог общей ячейки факта."""
    kit = primary_kit(
        (Row(group="group"), Row(group="group", refs=refs)),
        (Primary(amount="40"), Primary("invoice", "I-02", amount="60"))
        if refs
        else (Primary(amount="40"),),
    )
    first, second = kit.fin_rows
    second.fact_amount = first.fact_amount.model_copy(deep=True)
    tie(kit)
    if refs:
        tie(kit, 1, row=1)
    assert evaluate(kit, B06).findings == []


def test_b06_shared_credit_marker_does_not_merge_two_different_fact_cells() -> None:
    """Одинаковый amount_group при разных основаниях факта не объединяет строки."""
    kit = primary_kit(
        (Row(group="group", fact="60"), Row(group="group", fact="40", refs=(Ref(number="A-02"),))),
        (Primary(amount="62"), Primary(number="A-02", amount="40")),
    )
    tie(kit)
    tie(kit, 1, row=1)
    [finding] = evaluate(kit, B06).findings
    assert len(finding.compared) == 2 and finding.compared[0].entity_id == kit.fin_rows[0].id


def _invoice_kit(*extra: Primary, kind: PrimaryKind = "invoice") -> Kit:
    """Готовит счёт с подтверждённой ссылкой ФО и связанными приложениями."""
    kit = primary_kit((Row(refs=(Ref(kind, "I-01"),)),), (Primary(kind, "I-01"), *extra))
    tie(kit)
    return kit


def _payment_link(kit: Kit, method: str = "number", *, reversed_sides: bool = False) -> None:
    """Ставит связь оплаты по контракту 5.1 либо инвертирует стороны для контроля."""
    left, right = kit.primary_docs[1].id, kit.primary_docs[0].id
    if reversed_sides:
        left, right = right, left
    kit.links.append(
        Link(
            kind="payment_invoice",
            left_id=left,
            right_id=right,
            method="partial" if method == "partial" else "number",
            score=0.5 if method == "partial" else 1,
        )
    )


def test_e01_confirmed_payment_covers_named_invoice() -> None:
    """Оплата счёта подтверждена связью от платёжки к счёту."""
    kit = _invoice_kit(Primary("payment_order", "P-01", refs=(Ref("invoice", "I-01"),)))
    _payment_link(kit)
    assert evaluate(kit, E01).findings == []


def test_e01_named_invoice_without_payment_is_reported_once() -> None:
    """Документ без оплаты отмечается один раз с исходной ссылкой и счётом."""
    kit = _invoice_kit()
    ref = kit.fin_rows[0].doc_refs[0]
    kit.fin_rows[0].doc_refs.append(ref.model_copy(update={"id": "ref:duplicate"}))
    tie(kit, ref=1)
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "findings" and "платёж" in finding.message.lower()
    assert finding.compared[0].entity_id == ref.id
    assert finding.compared[0].evidence == ref.number.evidence
    assert finding.compared[1].entity_id == kit.primary_docs[0].id


@pytest.mark.parametrize(("written", "expected"), [("I-01", 0), ("I-99", 1)])
def test_e01_guarantee_letter_covers_only_its_invoice(written: str, expected: int) -> None:
    """Гарантийное письмо освобождает только однозначно названный счёт."""
    kit = _invoice_kit(Primary("letter", "L-01", refs=(Ref("invoice", written),)))
    assert len(evaluate(kit, E01).findings) == expected


def test_e01_offer_without_payment_is_exempt() -> None:
    """Счёт-оферта не требует платёжного поручения."""
    assert evaluate(_invoice_kit(kind="offer"), E01).findings == []


@pytest.mark.parametrize("stage", ["missing", "incomplete", "conflict"])
def test_e01_payment_reference_missing_or_different_invoice(stage: str) -> None:
    """Документ оплаты указывает на отсутствующий счёт или противоречит его реквизитам."""
    supplier = Primary("payment_order", "P-01", refs=(Ref("invoice", "I-02"),))
    candidates = (Primary("invoice", "I-02", issued=OTHER_DATE),) if stage == "conflict" else ()
    if stage == "incomplete":
        candidates = (Primary("other", "X-01"),)
    kit = primary_kit((Row(refs=()),), (supplier, *candidates))
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == ("manual" if stage == "incomplete" else "findings")
    ref = kit.primary_docs[0].refs[0]
    assert finding.compared[0].entity_id == ref.id
    if stage == "conflict":
        assert "отличается" in finding.message
        assert finding.compared[-1].evidence == kit.primary_docs[1].doc_date.evidence
    else:
        assert "не найден" in finding.message
        assert finding.compared[0].evidence == ref.number.evidence


@pytest.mark.parametrize("case", ["partial", "reversed", "unknown", "incomplete"])
def test_e01_uncertain_payment_is_manual(case: str) -> None:
    """Частичное совпадение, неполные результаты или неверное направление не доказывают оплату."""
    extra = Primary("other", "X-01") if case == "incomplete" else Primary("payment_order", "P-01")
    kit = _invoice_kit(extra)
    if case in {"partial", "reversed"}:
        _payment_link(
            kit, "partial" if case == "partial" else "number", reversed_sides=case == "reversed"
        )
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "manual"
    assert finding.compared[0].entity_id == kit.fin_rows[0].doc_refs[0].id


@pytest.mark.parametrize("payment_kind", ["salary", "tax", "contributions"])
def test_e01_payroll_payment_does_not_cover_supplier_invoice(
    payment_kind: Literal["advance", "salary", "tax", "contributions"],
) -> None:
    """Общий платёж организации не закрывает счёт поставщика."""
    kit = _invoice_kit(Primary("payment_order", "P-01"))
    kit.primary_docs[1].payment_kind = payment_kind
    _payment_link(kit)
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "findings"


@pytest.mark.parametrize("linked", [False, True])
def test_e01_one_payment_names_two_invoices(linked: bool) -> None:
    """Общую платёжку нельзя объявлять отсутствующей или подтверждать ею каждый счёт."""
    refs = (Ref("invoice", "I-01"), Ref("invoice", "I-02"))
    kit = primary_kit(
        (Row(refs=refs),),
        (
            Primary("invoice", "I-01"),
            Primary("invoice", "I-02"),
            Primary("payment_order", "P-01", amount="200", refs=refs),
        ),
    )
    tie(kit)
    tie(kit, 1, ref=1)
    if linked:
        kit.links.append(
            Link(
                kind="payment_invoice",
                left_id=kit.primary_docs[2].id,
                right_id=kit.primary_docs[0].id,
                method="partial",
                score=0.5,
            )
        )
    findings = evaluate(kit, E01).findings
    assert len(findings) == 2
    assert all(item.bucket == "manual" and "не найдено" not in item.message for item in findings)
    for item, ref in zip(findings, kit.primary_docs[2].refs, strict=True):
        [source] = [side for side in item.compared if side.entity_id == ref.id]
        assert source.evidence == ref.number.evidence


def test_e01_unrelated_payment_in_foreign_currency_cannot_back_invoice() -> None:
    """Платёж без ссылки на счёт и в другой валюте не подтверждает оплату."""
    kit = _invoice_kit(Primary("payment_order", "P-01", currency="USD"))
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "findings" and finding.severity == "high"
    assert "не найдено" in finding.message


def test_e01_unverified_invoice_reference_does_not_prove_missing_document() -> None:
    """Неподтверждённый номер без даты не доказывает отсутствие счёта."""
    payment = Primary("payment_order", "P-01", refs=(Ref("invoice", "I-01", None),))
    kit = primary_kit((Row(refs=()),), (payment,))
    kit.primary_docs[0].refs[0].number = ungrounded("I-01", "I-01")
    assert evaluate(kit, E01).findings == []


@pytest.mark.parametrize("kind", ["advance", "supplier"])
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("purpose", ["Аванс поставщику по счёту № A007", "Аванс по счёту № A007"])
def test_e01_explicit_supplier_advance_covers_invoice(
    kind: Literal["advance", "supplier"], structured: bool, purpose: str
) -> None:
    """Точный платёж поставщику сохраняет силу при классификации как аванс."""
    ref = Ref("invoice", "A007", None)
    inn = "0000000001"
    kit = primary_kit(
        (Row(refs=(Ref("invoice", "A007"),)),),
        (
            Primary("invoice", "A007", inn=inn),
            Primary(
                "payment_order",
                "P-01",
                refs=(ref,) if structured else (),
                inn=inn,
                purpose=purpose,
            ),
        ),
    )
    kit.primary_docs[1].payment_kind = kind
    tie(kit)
    _payment_link(kit)
    result = evaluate(kit, E01)
    assert not result.skipped and not result.findings


@pytest.mark.parametrize("kind", ["supplier", "advance"])
def test_e01_number_link_cannot_override_different_quoted_invoice(
    kind: Literal["supplier", "advance"],
) -> None:
    """При разных номерах в назначении и цитате даже точная связь требует сверки."""
    kit = _invoice_kit(Primary("payment_order", "P-01", purpose="Аванс поставщику по счёту № I-02"))
    payment = kit.primary_docs[1]
    payment.payment_kind = kind
    payment.purpose.value = "Аванс поставщику по счёту № I-01"
    _payment_link(kit)
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "manual"


def test_e01_wage_advance_is_excluded_even_when_supplier_is_mentioned() -> None:
    """Упоминание поставщика не отменяет указание на оплату труда."""
    purpose = "Аванс в счёт оплаты труда менеджера по работе с поставщиками"
    kit = _invoice_kit(Primary("payment_order", "P-01", purpose=purpose))
    kit.primary_docs[1].payment_kind = "advance"
    _payment_link(kit, "partial")
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "findings" and finding.severity == "high"


@pytest.mark.parametrize(
    ("purpose", "method"),
    [
        ("Аванс по счёту № I-01", "partial"),
        ("Аванс по счёту № I-01 от 09.04.2026", "number"),
        ("Аванс соисполнителю", "partial"),
    ],
)
def test_e01_advance_without_sufficient_invoice_evidence_is_manual(
    purpose: str, method: str
) -> None:
    """Коммерческий аванс при слабой связи или сложном назначении требует ручной сверки."""
    kit = _invoice_kit(Primary("payment_order", "P-01", purpose=purpose))
    kit.primary_docs[1].payment_kind = "advance"
    _payment_link(kit, method)
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "manual"


def test_e01_payroll_advance_with_same_amount_does_not_cover_invoice() -> None:
    """Аванс по зарплате не закрывает счёт даже при совпадении суммы."""
    kit = _invoice_kit(Primary("payment_order", "P-01", purpose="Аванс по зарплате"))
    kit.primary_docs[1].payment_kind = "advance"
    _payment_link(kit, "partial")
    [finding] = evaluate(kit, E01).findings
    assert finding.bucket == "findings" and finding.severity == "high"
    assert finding.compared[0].entity_id == kit.fin_rows[0].doc_refs[0].id


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("state", ["missing", "present", "incomplete"])
@pytest.mark.parametrize("kind", ["supplier", "advance"])
def test_e01_explicit_invoice_in_payment_purpose(
    structured: bool, state: str, kind: Literal["supplier", "advance"]
) -> None:
    """Прямая ссылка в назначении не теряется без refs и не дублируется при их наличии."""
    refs = (Ref("invoice", "A007", None),) if structured else ()
    purpose = "Аванс по счёту № A007" if kind == "advance" else "Оплата по счёту № A007"
    payment = Primary("payment_order", "P-01", refs=refs, purpose=purpose)
    invoice = Primary("invoice", "A007" if state == "present" else "A008")
    extra = (Primary("other", "X-01"),) if state == "incomplete" else ()
    kit = primary_kit((Row(refs=()),), (payment, invoice, *extra))
    kit.primary_docs[0].payment_kind = kind
    before = kit.model_dump()
    result = evaluate(kit, E01)
    assert not result.skipped and kit.model_dump() == before
    if state == "present":
        assert not result.findings
        return
    [finding] = result.findings
    assert finding.bucket == ("manual" if state == "incomplete" else "findings")
    if state == "missing":
        assert finding.severity == "high" and "не найден" in finding.message
    doc = kit.primary_docs[0]
    source = finding.compared[0]
    if structured:
        assert source.entity_id == doc.refs[0].id
        assert source.evidence == doc.refs[0].number.evidence
    else:
        assert source.entity_id == doc.id and source.evidence == doc.purpose.evidence


@pytest.mark.parametrize(
    "purpose",
    [
        "Оплата по договору № A007",
        "Оплата по счёту-фактуре № A007",
        "Перевод на расчётный счёт № 00000000000000000001",
    ],
)
def test_e01_non_invoice_number_in_purpose_is_not_an_invoice(purpose: str) -> None:
    """Номер договора, счёта-фактуры или банковского счёта не означает ссылку на счёт к оплате."""
    kit = primary_kit((Row(refs=()),), (Primary("payment_order", "P-01", purpose=purpose),))
    result = evaluate(kit, E01)
    assert not result.skipped and not result.findings


@pytest.mark.parametrize("issue", ["ungrounded", "page", "quote"])
def test_e01_purpose_needs_its_own_confirmed_number(issue: str) -> None:
    """Отсутствие счёта нельзя доказывать чужой страницей или неподтверждённым номером."""
    purpose = "Оплата по счёту № A007"
    kit = primary_kit((Row(refs=()),), (Primary("payment_order", "P-01", purpose=purpose),))
    [payment] = kit.primary_docs
    assert payment.purpose.evidence is not None
    if issue == "ungrounded":
        payment.purpose = ungrounded(purpose, purpose)
    elif issue == "page":
        payment.purpose.evidence.page = 2
    else:
        payment.purpose.evidence.quote = "Оплата по счёту № A008"
    result = evaluate(kit, E01)
    assert not result.skipped and not result.findings


@pytest.mark.parametrize(
    ("names", "bucket"),
    [(("A007",), "findings"), (("A007/26-2",), None), (("A007/26-2", "A007/26-2"), "manual")],
)
def test_e01_compound_purpose_number_stays_whole_and_requires_unique_invoice(
    names: tuple[str, ...], bucket: str | None
) -> None:
    """Составной номер сверяется целиком, а дубли счёта требуют ручной проверки."""
    payment = Primary("payment_order", "P-01", purpose="Оплата по счёту № A007/26-2")
    kit = primary_kit((Row(refs=()),), (payment, *(Primary("invoice", name) for name in names)))
    findings = evaluate(kit, E01).findings
    if bucket is None:
        assert not findings
    else:
        [finding] = findings
        assert finding.bucket == bucket
        assert finding.compared[0].evidence == kit.primary_docs[0].purpose.evidence


@pytest.mark.parametrize(
    "purpose",
    [
        "Оплата по счёту № A007 и A008",
        "Оплата по счёту № 10.12.2026",
        "Оплата по счёту № 2026-12-10",
        "Оплата по счёту № 100.00",
    ],
)
def test_e01_purpose_rejects_ambiguous_lists_dates_and_amounts(purpose: str) -> None:
    """Список, дата и сумма не дают основания для поиска одного счёта."""
    kit = primary_kit((Row(refs=()),), (Primary("payment_order", "P-01", purpose=purpose),))
    assert not evaluate(kit, E01).findings


def test_e02_exchange_rate_document_covers_a_foreign_expense() -> None:
    """Наличие документа с курсом достаточно независимо от его даты."""
    kit = primary_kit((Row(currency="CNY"),), (Primary("fx_rate", "F-01", OTHER_DATE),))
    assert evaluate(kit, E02).findings == []


def test_e02_missing_rate_is_reported_once_with_original_expense() -> None:
    """Повтор валютного факта не размножает запись об одном недостающем документе."""
    kit = primary_kit((Row(currency="CNY"), Row(currency="CNY")), documents=())
    [finding] = evaluate(kit, E02).findings
    first = kit.fin_rows[0]
    assert finding.bucket == "findings" and "курс" in finding.message
    assert finding.compared[0].entity_id == first.id
    assert finding.compared[0].evidence == first.fact_amount.evidence
    assert finding.compared[-1].value is None
    reversed_kit = kit.model_copy(update={"fin_rows": list(reversed(kit.fin_rows))})
    assert evaluate(reversed_kit, E02).findings == [finding]


@pytest.mark.parametrize(
    "issue", ["rub", "absent", "foreign_evidence", "ungrounded", "zero", "unknown_currency"]
)
def test_e02_requires_a_confirmed_foreign_expense(issue: str) -> None:
    """Неизвестный или рублёвый факт и подтверждённый ноль не требуют курса."""
    currency = {"rub": "RUB", "unknown_currency": ""}.get(issue, "CNY")
    fact = {"absent": None, "zero": "0"}.get(issue, "100")
    kit = primary_kit((Row(currency=currency, fact=fact),), documents=())
    row = kit.fin_rows[0]
    if issue == "foreign_evidence":
        assert row.fact_amount.evidence is not None
        row.fact_amount.evidence.page = 1
    elif issue == "ungrounded":
        row.fact_amount = ungrounded("100", Decimal(100))
    assert evaluate(kit, E02).findings == []


@pytest.mark.parametrize("case", ["other", "unreadable", "unverified_rate"])
def test_e02_incomplete_primary_turns_exchange_rate_absence_into_manual(case: str) -> None:
    """Неполное чтение и непроверенное приложение требуют ручной сверки курса."""
    kit = primary_kit(
        (Row(currency="CNY"),), (Primary("fx_rate" if case == "unverified_rate" else "other"),)
    )
    if case == "unreadable":
        kit.documents[0].pages[2].readable = False
        kit.primary_docs.clear()
    elif case == "unverified_rate":
        doc = kit.primary_docs[0]
        doc.evidence = None
        doc.number = absent()
        doc.doc_date = absent()
    [finding] = evaluate(kit, E02).findings
    assert finding.bucket == "manual" and "не полностью" in finding.message


def test_b04_unlinked_single_candidate_does_not_duplicate_a_manual_check() -> None:
    """Прямая и обратная сверки не повторяют ручную проверку единственной пары."""
    kit = primary_kit(documents=(Primary(number="A-09", issued=None),))
    [finding] = evaluate(kit, B04).findings
    assert finding.bucket == "manual"
    assert finding.compared[0].entity_id == kit.fin_rows[0].doc_refs[0].id
    assert finding.compared[1].entity_id == kit.primary_docs[0].id
    assert finding.compared[1].evidence == kit.primary_docs[0].number.evidence


def test_b04_vlm_without_physical_lines_is_manual() -> None:
    """Подтверждённый реквизит VLM без line_ids проходит только в ручной список."""
    kit = primary_kit(documents=())
    evidence = kit.fin_rows[0].doc_refs[0].number.evidence
    assert evidence is not None
    evidence.channel = "vlm"
    evidence.line_ids = []
    [finding] = evaluate(kit, B04).findings
    assert finding.bucket == "manual"
    assert finding.compared[0].evidence == evidence


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_primary_check_modes_use_published_configuration(check_id: str) -> None:
    """Штатные настройки меняют направление записи и сохраняют замечание."""
    if check_id == B04:
        kit = primary_kit(documents=())
    elif check_id == B05:
        kit = primary_kit((Row(pages=(4,), pages_text="4"),))
        tie(kit)
    elif check_id == B06:
        kit = primary_kit(documents=(Primary(amount="100.02"),))
        tie(kit)
    elif check_id == E01:
        kit = _invoice_kit()
    else:
        kit = primary_kit((Row(currency="CNY"),))

    on_rules = RULES_ON.model_copy(deep=True)
    silent_rules = rules_silent()
    off_rules = on_rules.model_copy(deep=True)
    off_rules.checks[check_id].mode = "off"
    assert on_rules.checks[check_id].mode == "on"
    assert silent_rules.checks[check_id].mode == "silent"
    for rules in (on_rules, silent_rules, off_rules):
        selected = rules.checks[check_id]
        rules.checks = {rule: RuleConfig(mode="off") for rule in REGISTRY}
        rules.checks[check_id] = selected

    active, silent, off = (checks.run(kit, rules) for rules in (on_rules, silent_rules, off_rules))
    [finding] = active.findings
    assert finding.check_id == check_id and finding.id
    assert finding.severity == ("medium" if check_id in {B05, B06} else "high")
    assert not active.silent and not active.skipped
    assert silent.silent == [finding] and not silent.findings and not silent.skipped
    assert not off.findings and not off.silent and not off.skipped


def test_primary_checks_keep_independent_results_without_links() -> None:
    """Без сопоставления пропуск одной проверки не блокирует остальные."""
    kit = primary_kit((Row(currency="CNY"),), documents=())
    rules = RULES_ON.model_copy(deep=True)
    rules.checks = {
        rule: rules.checks[rule] if rule in CHECK_IDS else RuleConfig(mode="off")
        for rule in REGISTRY
    }
    result = checks.run(kit, rules)
    assert {finding.check_id for finding in result.findings} == {B04, E02}
    assert {item.check_id for item in result.skipped} == {B05, B06, E01}
    assert all("нет первички" in item.reason for item in result.skipped)
