from datetime import date
from itertools import permutations
from typing import Literal

import pytest

from auditor import checks
from auditor.checks import registry
from auditor.checks.b07_contract_details import _compare_headers
from auditor.config import RuleConfig
from auditor.models import DocHeader, Kit, KitMeta, ParsedDocument, kit_id_for
from tests.checks.test_totals import NO_NORMS, RULES_ON, load_kit
from tests.factories import absent, make_parsed_doc, quoted, rules_silent, ungrounded

CONTRACT_DATE = date(2026, 12, 12)
OTHER_DATE = date(2025, 12, 12)
CHECK_ID = "B07_contract_details"
type HeaderKind = Literal["act", "upd", "invoice", "content_report", "fin_report"]


def contract_header(
    kind: HeaderKind,
    number: str = "A123",
    signed_on: date = CONTRACT_DATE,
    *,
    raw_number: str | None = None,
    raw_date: str | None = None,
    document: ParsedDocument | None = None,
) -> DocHeader:
    number_text = raw_number if raw_number is not None else number
    date_text = raw_date if raw_date is not None else signed_on.isoformat()
    doc = (
        document
        if document is not None
        else make_parsed_doc([number_text, date_text], name=f"synthetic-b07-{kind}.pdf")
    )
    return DocHeader(
        id=f"header:{doc.doc_id}:{kind}",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        kind=kind,
        evidence=None,
        number=absent(),
        doc_date=absent(),
        contract_number=quoted(doc, number, number_text),
        contract_date=quoted(doc, signed_on, date_text),
        period=absent(),
        fact_period=absent(),
        plan_total=absent(),
        fact_total=absent(),
        subtotal=absent(),
        deduction=absent(),
        vat_rate=absent(),
        vat=absent(),
        total=absent(),
    )


@pytest.mark.parametrize(
    ("number", "signed_on", "number_kind", "date_kind"),
    [
        pytest.param("A123", CONTRACT_DATE, "equal", "equal", id="equal"),
        pytest.param("A124", CONTRACT_DATE, "different", "equal", id="number"),
        pytest.param("124", CONTRACT_DATE, "different", "equal", id="series-tail-mismatch"),
        pytest.param("A123", OTHER_DATE, "equal", "different", id="date"),
        pytest.param("A123", date(2026, 12, 13), "equal", "different", id="date-day"),
        pytest.param("A123", date(2026, 11, 12), "equal", "different", id="date-month"),
        pytest.param("A124", OTHER_DATE, "different", "different", id="both"),
        pytest.param("123", CONTRACT_DATE, "missing_series_letter", "equal", id="series"),
        pytest.param("123", OTHER_DATE, "missing_series_letter", "different", id="series-and-date"),
    ],
)
def test_number_and_date_compared_independently(
    number: str, signed_on: date, number_kind: str, date_kind: str
) -> None:
    """Номер и дата сравниваются независимо."""
    result = _compare_headers(contract_header("act"), contract_header("invoice", number, signed_on))

    assert result.contract_number is not None and result.contract_date is not None
    assert (result.contract_number.kind, result.contract_date.kind) == (number_kind, date_kind)


def test_equal_values_with_different_raw() -> None:
    """Равные значения при разном raw считаются равными."""
    left = contract_header("act", raw_number="№ А 123", raw_date="12 декабря 2026")
    right = contract_header("invoice", raw_number="A123", raw_date="12.12.2026")

    result = _compare_headers(left, right)

    assert result.contract_number is not None and result.contract_date is not None
    assert result.contract_number.kind == result.contract_date.kind == "equal"
    assert result.contract_number.left.raw != result.contract_number.right.raw
    assert result.contract_date.left.raw != result.contract_date.right.raw


@pytest.mark.parametrize("field", ["contract_number", "contract_date"])
@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("status", ["absent", "ungrounded"])
def test_absent_or_unconfirmed_field_excluded_from_comparison(
    field: Literal["contract_number", "contract_date"], side: str, status: str
) -> None:
    """Отсутствующее или неподтверждённое поле исключается из сравнения."""
    left, right = contract_header("act"), contract_header("invoice", "A124", OTHER_DATE)
    header = left if side == "left" else right
    sourced = getattr(header, field)
    missing = absent() if status == "absent" else ungrounded(sourced.raw, sourced.value)
    changed = header.model_copy(update={field: missing})

    result = _compare_headers(changed, right) if side == "left" else _compare_headers(left, changed)

    other = result.contract_date if field == "contract_number" else result.contract_number
    assert getattr(result, field) is None
    assert other is not None and other.kind == "different"


@pytest.mark.parametrize("missing", ["value", "evidence"])
def test_comparison_requires_value_and_evidence_even_when_grounded(missing: str) -> None:
    """Сравнение требует value и evidence даже при grounded."""
    left, right = contract_header("act"), contract_header("invoice", "A124", OTHER_DATE)
    incomplete = left.contract_number.model_copy(update={missing: None})
    left = left.model_copy(update={"contract_number": incomplete})

    result = _compare_headers(left, right)

    assert result.contract_number is None
    assert result.contract_date is not None and result.contract_date.kind == "different"


@pytest.mark.parametrize("number", ["A123", "A124", "123"])
def test_header_order_swaps_comparison_sides(number: str) -> None:
    """Перестановка шапок меняет стороны сравнения."""
    act = contract_header("act", raw_number="№ А123")
    invoice = contract_header("invoice", number, OTHER_DATE)

    forward = _compare_headers(act, invoice)
    backward = _compare_headers(invoice, act)

    for first, second in (
        (forward.contract_number, backward.contract_number),
        (forward.contract_date, backward.contract_date),
    ):
        assert first is not None and second is not None
        assert first.kind == second.kind
        assert first.left is second.right
        assert first.right is second.left
    assert forward.contract_number is not None and backward.contract_number is not None
    assert forward.contract_number.missing_series_on == ("right" if number == "123" else None)
    assert backward.contract_number.missing_series_on == ("left" if number == "123" else None)


def test_comparison_keeps_evidence_and_source_text() -> None:
    """Сравнение сохраняет основания и исходный текст."""
    left = contract_header("act", raw_number="№ А 123", raw_date="12 декабря 2026")
    right = contract_header("invoice", "A124", OTHER_DATE, raw_number="№ А124", raw_date="12/12/25")
    snapshots = (left.model_dump(), right.model_dump())

    result = _compare_headers(left, right)

    assert result.contract_number is not None and result.contract_date is not None
    for comparison, expected_left, expected_right in (
        (result.contract_number, left.contract_number, right.contract_number),
        (result.contract_date, left.contract_date, right.contract_date),
    ):
        assert comparison.left is expected_left
        assert comparison.right is expected_right
        assert comparison.left.evidence is expected_left.evidence
        assert comparison.right.evidence is expected_right.evidence
    assert (left.model_dump(), right.model_dump()) == snapshots


@pytest.mark.parametrize("field", ["contract_number", "contract_date"])
@pytest.mark.parametrize("side", ["left", "right"])
def test_vlm_without_lines_marked_only_on_its_own_detail(
    field: Literal["contract_number", "contract_date"], side: str
) -> None:
    """VLM без строк отмечается только у своего реквизита."""
    left, right = contract_header("act"), contract_header("invoice", "A124", OTHER_DATE)
    header = left if side == "left" else right
    sourced = getattr(header, field)
    assert sourced.evidence is not None
    evidence = sourced.evidence.model_copy(update={"channel": "vlm", "line_ids": []})
    changed = header.model_copy(update={field: sourced.model_copy(update={"evidence": evidence})})

    result = _compare_headers(changed, right) if side == "left" else _compare_headers(left, changed)

    assert result.contract_number is not None and result.contract_date is not None
    assert result.contract_number.has_vlm_without_lines == (field == "contract_number")
    assert result.contract_date.has_vlm_without_lines == (field == "contract_date")


@pytest.mark.parametrize(("channel", "line_ids"), [("vlm", [1]), ("ocr", [1]), ("text", [])])
def test_evidence_with_line_or_without_vlm_gets_no_flag(channel: str, line_ids: list[int]) -> None:
    """Основание со строкой или без VLM не получает признак."""
    left, right = contract_header("act"), contract_header("invoice", "A124")
    assert left.contract_number.evidence is not None
    evidence = left.contract_number.evidence.model_copy(
        update={"channel": channel, "line_ids": line_ids}
    )
    left.contract_number = left.contract_number.model_copy(update={"evidence": evidence})

    result = _compare_headers(left, right)

    assert result.contract_number is not None
    assert not result.contract_number.has_vlm_without_lines


def contract_kit(*documents_data: tuple[HeaderKind, str, date]) -> Kit:
    documents = []
    headers = []
    for i, (kind, number, signed_on) in enumerate(documents_data):
        doc = make_parsed_doc([number, signed_on.isoformat()], name=f"synthetic-b07-{i}-{kind}.pdf")
        documents.append(doc)
        headers.append(contract_header(kind, number, signed_on, document=doc))
    return Kit(
        kit_id=kit_id_for(doc.doc_id for doc in documents),
        documents=documents,
        segments=[],
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        headers=headers,
        work_items=[],
        act_rows=[],
        fin_rows=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


def run_b07(kit: Kit, mode: Literal["on", "silent", "off"] = "on") -> checks.CheckResult:
    rules = (rules_silent() if mode == "silent" else RULES_ON).model_copy(deep=True)
    for check_id in registry.REGISTRY:
        if check_id != CHECK_ID or mode == "off":
            rules.checks[check_id] = RuleConfig(mode="off")
    return checks.run(kit, rules, norms=NO_NORMS)


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_config_registers_b07_with_required_mode(mode: str) -> None:
    """Конфигурация регистрирует B07 с нужным режимом."""
    assert CHECK_ID in registry.REGISTRY
    config = RULES_ON if mode == "on" else rules_silent()
    assert config.checks[CHECK_ID].mode == mode


@pytest.mark.parametrize("mode", ["on", "silent", "off"])
def test_b07_keeps_both_quotes_ids_and_regular_category_on_discrepancy(
    mode: Literal["on", "silent", "off"],
) -> None:
    """B07 сохраняет обе цитаты, id и обычную категорию при расхождении."""
    kit = contract_kit(("act", "A123", CONTRACT_DATE), ("invoice", "A124", CONTRACT_DATE))
    result = run_b07(kit, mode)
    assert not result.skipped
    if mode == "off":
        assert not result.findings and not result.silent
        return
    [item] = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    assert item.check_id == CHECK_ID and item.bucket == "findings" and item.type == "B"
    assert [side.value for side in item.compared] == ["A123", "A124"]
    assert [side.entity_id for side in item.compared] == [header.id for header in kit.headers]
    assert [side.evidence for side in item.compared] == [
        header.contract_number.evidence for header in kit.headers
    ]
    assert item.norm is not None and item.norm.source == "inconsistency"


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("number", ["A124", "123"])
def test_number_and_date_saved_with_manual_category(
    number: str, mode: Literal["on", "silent"]
) -> None:
    """Номер и дата сохраняются с учётом категории ручной проверки."""
    kit = contract_kit(("act", "A123", CONTRACT_DATE), ("invoice", number, OTHER_DATE))

    result = run_b07(kit, mode)
    findings, inactive = (
        (result.findings, result.silent) if mode == "on" else (result.silent, result.findings)
    )
    assert not inactive

    if number == "123":
        assert len(findings) == 2
        ordinary = next(item for item in findings if item.bucket == "findings")
        manual = next(item for item in findings if item.bucket == "manual")
        assert [side.value for side in ordinary.compared] == [
            CONTRACT_DATE.isoformat(),
            OTHER_DATE.isoformat(),
        ]
        assert [side.value for side in manual.compared] == ["123", "A123"]
        assert manual.compared[0].entity_id == kit.headers[1].id
    else:
        [item] = findings
        assert item.bucket == "findings"
        assert [side.value for side in item.compared] == [
            "A123",
            "A124",
            CONTRACT_DATE.isoformat(),
            OTHER_DATE.isoformat(),
        ]
        assert [side.evidence for side in item.compared] == [
            kit.headers[0].contract_number.evidence,
            kit.headers[1].contract_number.evidence,
            kit.headers[0].contract_date.evidence,
            kit.headers[1].contract_date.evidence,
        ]


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize("short_first", [True, False])
@pytest.mark.parametrize("tail", ["123/2026", "012-04"])
def test_missing_letter_before_compound_number_keeps_date_category(
    tail: str, short_first: bool, mode: Literal["on", "silent"]
) -> None:
    """Пропуск буквы перед составным номером не меняет категорию даты."""
    first, second = (tail, f"A{tail}") if short_first else (f"A{tail}", tail)
    kit = contract_kit(("act", first, CONTRACT_DATE), ("invoice", second, OTHER_DATE))
    result = run_b07(kit, mode)
    items = result.findings if mode == "on" else result.silent
    assert len(items) == 2
    number = next(item for item in items if item.bucket == "manual")
    signed = next(item for item in items if item.bucket == "findings")
    ordered = kit.headers if short_first else kit.headers[::-1]
    assert [side.value for side in number.compared] == [tail, f"A{tail}"]
    assert [side.entity_id for side in number.compared] == [header.id for header in ordered]
    assert [side.evidence for side in number.compared] == [
        header.contract_number.evidence for header in ordered
    ]
    assert [side.evidence for side in signed.compared] == [
        header.contract_date.evidence for header in kit.headers
    ]


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("A123/2026", "124/2026"),
        ("A123/2026", "123/2025"),
        ("0123/2026", "123/2026"),
        ("A-123", "123"),
    ],
)
def test_other_number_difference_is_not_missing_letter(left: str, right: str) -> None:
    """Другое различие в номерах не считается пропуском буквы."""
    kit = contract_kit(("act", left, CONTRACT_DATE), ("invoice", right, CONTRACT_DATE))

    [item] = run_b07(kit).findings

    assert item.bucket == "findings"
    assert [side.value for side in item.compared] == [left, right]


def test_b07_checks_all_header_kinds_and_same_kind_documents() -> None:
    """B07 сверяет все виды шапок и документы одного вида."""
    kit = contract_kit(
        ("act", "A123", CONTRACT_DATE),
        ("upd", "A123", CONTRACT_DATE),
        ("invoice", "A123", CONTRACT_DATE),
        ("invoice", "A124", CONTRACT_DATE),
        ("content_report", "A123", CONTRACT_DATE),
        ("fin_report", "A123", CONTRACT_DATE),
    )
    result = run_b07(kit)
    outlier = kit.headers[3].id
    expected_pairs = {
        frozenset((outlier, header.id)) for header in kit.headers if header.id != outlier
    }
    assert {
        frozenset(side.entity_id for side in item.compared) for item in result.findings
    } == expected_pairs
    assert len({item.id for item in result.findings}) == len(expected_pairs)
    for ordered in (kit.headers[::-1], [*kit.headers[2:], *kit.headers[:2]]):
        assert run_b07(kit.model_copy(update={"headers": ordered})) == result


def test_b07_fingerprints_ignore_document_order_and_raw() -> None:
    """Отпечатки B07 не зависят от порядка документов и raw."""
    kit = contract_kit(
        ("act", "A123", CONTRACT_DATE),
        ("invoice", "A124", OTHER_DATE),
        ("fin_report", "A125", OTHER_DATE),
    )
    result = run_b07(kit)
    assert len(result.findings) == 3
    kit.headers[0].contract_number.raw = "№ А 123"
    for ordered in permutations(kit.headers):
        altered = kit.model_copy(
            update={"headers": list(ordered), "documents": kit.documents[::-1]}
        )
        assert run_b07(altered) == result


@pytest.mark.parametrize("status", ["absent", "ungrounded", "foreign"])
def test_missing_number_does_not_cancel_confirmed_date_check(status: str) -> None:
    """Пропуск номера не отменяет проверку подтверждённой даты."""
    kit = contract_kit(("act", "A123", CONTRACT_DATE), ("invoice", "A124", OTHER_DATE))
    left, right = kit.headers
    if status == "absent":
        left.contract_number = absent()
    elif status == "ungrounded":
        left.contract_number = ungrounded("A123", "A123")
    else:
        left.contract_number = left.contract_number.model_copy(
            update={"evidence": right.contract_number.evidence}
        )

    [item] = run_b07(kit).findings

    assert [side.value for side in item.compared] == [
        CONTRACT_DATE.isoformat(),
        OTHER_DATE.isoformat(),
    ]


def test_b07_equal_canonical_number_with_different_raw_gives_no_finding() -> None:
    """B07: равный канонический номер с разным raw не создаёт замечание."""
    kit = contract_kit(("act", "A123", CONTRACT_DATE), ("upd", "A123", CONTRACT_DATE))
    kit.headers[0].contract_number.raw = "№ А 123"
    assert not run_b07(kit).findings


@pytest.mark.parametrize("count", [0, 1])
def test_b07_without_header_pair_finishes_without_findings_or_skips(count: int) -> None:
    """B07 без пары шапок завершается без замечаний и пропусков."""
    headers: list[tuple[HeaderKind, str, date]] = [("fin_report", "A123", CONTRACT_DATE)] * count
    result = run_b07(contract_kit(*headers))
    assert (result.findings, result.silent, result.skipped) == ([], [], [])


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_b07_vlm_without_lines_sends_discrepancy_to_manual(mode: Literal["on", "silent"]) -> None:
    """B07: VLM без строк направляет расхождение в ручную проверку."""
    kit = contract_kit(("act", "A123", CONTRACT_DATE), ("invoice", "A124", CONTRACT_DATE))
    field = kit.headers[1].contract_number
    assert field.evidence is not None
    field.evidence = field.evidence.model_copy(update={"channel": "vlm", "line_ids": []})
    result = run_b07(kit, mode)
    [item] = result.findings if mode == "on" else result.silent
    assert item.bucket == "manual"
    assert item.compared[-1].evidence == field.evidence


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("name", "expected"), [("kit_min.json", []), ("kit_err.json", ["B01_totals"])]
)
def test_b07_in_full_registry_keeps_shared_fixture_results(
    name: str,
    expected: list[str],
    mode: str,
) -> None:
    """B07 в полном реестре сохраняет результаты общих фикстур."""
    rules = RULES_ON if mode == "on" else rules_silent()
    result = checks.run(load_kit(name), rules, norms=NO_NORMS)
    items, empty = (
        (result.findings, result.silent) if mode == "on" else (result.silent, result.findings)
    )
    assert not empty and not result.skipped
    assert [item.check_id for item in items] == expected
