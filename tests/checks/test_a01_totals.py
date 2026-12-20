from decimal import Decimal, localcontext
from typing import Literal

import pytest

from auditor.models import ActRow, DocHeader, Kit, KitMeta, Segment, Sourced, kit_id_for
from tests.checks.test_a01_arithmetic import CHECK_ID, RULES_ON, run_a01
from tests.factories import absent, found, make_parsed_doc, quoted, rules_silent, ungrounded


def act_document(
    *,
    kind: Literal["act", "upd"] = "act",
    name: str = "a01-totals",
    gross: tuple[str | None, ...] = ("720.00", "720.00"),
    price: str | None = "300.00",
    net: tuple[str | None, ...] | None = None,
    subtotal: str | None = "1440.00",
    deduction: str | None = "240.00",
    total: str | None = "1200.00",
    rate: str | None = "20",
    vat: str | None = "200.00",
    exempt: bool = False,
    vat_quote: str | None = None,
    subtotal_quote: str | None = None,
    last_row_on_next_page: bool = False,
) -> Kit:
    printed = {
        "subtotal": (subtotal, f"ВСЕГО {subtotal}"),
        "deduction": (deduction, f"Неподтверждённые расходы {deduction}"),
        "total": (total, f"ИТОГО {total}"),
        "vat_rate": (rate, f"Ставка НДС {rate}%"),
        "vat": (vat, "НДС не облагается" if exempt else f"Сумма НДС {vat}"),
    }
    if subtotal_quote is not None:
        printed["subtotal"] = (subtotal, subtotal_quote)
    if vat_quote is not None:
        printed["vat"] = (vat, vat_quote)
    net = net if net is not None else ("600.00",) * len(gross)
    positions = [
        f"Позиция {i}: 2 шт. по {price}, без налога {amount}" for i, amount in enumerate(net, 1)
    ]
    row_lines = [
        f"{position}, с налогом {amount}" if amount is not None else position
        for position, amount in zip(positions, gross, strict=True)
    ]
    first_page_rows = row_lines[:-1] if last_row_on_next_page else row_lines
    doc = make_parsed_doc(
        [*first_page_rows, *(quote for value, quote in printed.values() if value is not None)],
        name=f"{name}-{kind}.pdf",
        extra_pages=[row_lines[-1:]] if last_row_on_next_page else [],
    )

    def sourced(value: str | None, quote: str) -> Sourced[Decimal]:
        return absent() if value is None else quoted(doc, Decimal(value), quote)

    header = DocHeader(
        id=f"header:{doc.doc_id}:{kind}",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        kind=kind,
        evidence=None,
        number=absent(),
        doc_date=absent(),
        contract_number=absent(),
        contract_date=absent(),
        period=absent(),
        fact_period=absent(),
        plan_total=absent(),
        fact_total=absent(),
        subtotal=sourced(*printed["subtotal"]),
        deduction=sourced(*printed["deduction"]),
        total=sourced(*printed["total"]),
        vat_rate=sourced(*printed["vat_rate"]),
        vat=sourced(*printed["vat"]),
    )
    rows = [
        ActRow(
            id=f"act_row:{doc.doc_id}:{i}",
            doc_id=doc.doc_id,
            page_from=2 if last_row_on_next_page and i == len(gross) else 1,
            page_to=2 if last_row_on_next_page and i == len(gross) else 1,
            evidence=found(doc, line),
            number=quoted(doc, str(i), f"Позиция {i}:"),
            name=absent(),
            unit=quoted(doc, "шт.", f"Позиция {i}: 2 шт."),
            plan_qty=absent(),
            plan_amount=absent(),
            fact_qty=sourced("2", f"Позиция {i}: 2"),
            price=sourced(price, f"Позиция {i}: 2 шт. по {price}"),
            fact_amount=sourced(amount, line),
            fact_amount_net=sourced(net[i - 1], position),
        )
        for i, (amount, position, line) in enumerate(
            zip(gross, positions, row_lines, strict=True), 1
        )
    ]
    return Kit(
        documents=[doc],
        segments=[Segment(doc_id=doc.doc_id, kind=kind, primary_kind=None, page_from=1, page_to=1)],
        kit_id=kit_id_for([doc.doc_id]),
        meta=KitMeta(period=absent(), regulation_edition=None, event_window=None),
        headers=[header],
        act_rows=rows,
        work_items=[],
        labor_statements=[],
        fin_rows=[],
        primary_docs=[],
        sections=[],
        figures=[],
        links=[],
    )


def update_header(kit: Kit, **fields: object) -> Kit:
    return kit.model_copy(update={"headers": [kit.headers[0].model_copy(update=fields)]})


@pytest.mark.parametrize("default", [True, False], ids=["working", "test"])
def test_both_configs_set_independent_tolerances(default: bool) -> None:
    """Обе конфигурации задают независимые допуски."""
    rule = (rules_silent() if default else RULES_ON).checks[CHECK_ID]
    assert rule.params["line_tolerance"] == rule.params["total_tolerance"] == "0.01"


@pytest.mark.parametrize("kind", ["act", "upd"])
def test_act_and_upd_agree_on_totals_deductions_and_vat(kind: Literal["act", "upd"]) -> None:
    """Акт и УПД согласуют итоги, вычеты и НДС."""
    assert not run_a01(act_document(kind=kind)).findings


@pytest.mark.parametrize(
    ("field", "at_boundary", "outside", "expected"),
    [
        ("subtotal", "1439.99", "1439.98", "1440,00"),
        ("total", "1199.99", "1199.98", "1200,00"),
        ("vat", "200.01", "200.02", "200,00"),
    ],
)
def test_totals_compared_with_inclusive_tolerance(
    field: str, at_boundary: str, outside: str, expected: str
) -> None:
    """Итоги сравниваются с включительным допуском."""

    def document_with(value: str) -> Kit:
        if field == "subtotal":
            return act_document(subtotal=value, total=None)
        if field == "total":
            return act_document(total=value)
        return act_document(vat=value)

    assert not run_a01(document_with(at_boundary)).findings
    [item] = run_a01(document_with(outside)).findings
    assert item.compared[1].value == expected


@pytest.mark.parametrize(
    ("line", "total", "values"),
    [("0.02", "0.01", ["1199,98"]), ("0.01", "0.02", ["600,00", "600,00"])],
)
def test_row_and_total_tolerances_act_independently(
    line: str, total: str, values: list[str]
) -> None:
    """Допуски строки и итога действуют независимо."""
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID].params.update(line_tolerance=line, total_tolerance=total)
    kit = act_document(price="300.01", total="1199.98")

    assert [item.compared[0].value for item in run_a01(kit, rules).findings] == values


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_total_keeps_evidence_of_header_and_all_rows(mode: str) -> None:
    """Итог сохраняет основания шапки и всех строк."""
    kit = act_document(kind="upd", subtotal="1400.00", total=None)
    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    [item] = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    assert [side.value for side in item.compared] == ["1400,00", "1440,00", "720,00", "720,00"]
    assert [side.entity_id for side in item.compared] == [
        kit.headers[0].id,
        None,
        *(row.id for row in kit.act_rows),
    ]
    assert [side.evidence for side in item.compared] == [
        kit.headers[0].subtotal.evidence,
        None,
        *(row.fact_amount.evidence for row in kit.act_rows),
    ]
    assert run_a01(kit.model_copy(update={"act_rows": kit.act_rows[::-1]}), rules) == result


def test_deduction_and_vat_give_separate_findings_with_source_fields() -> None:
    """Вычет и НДС дают отдельные замечания с исходными полями."""
    kit = act_document(total="1190.00", vat="200.00")
    [deduction, vat] = run_a01(kit).findings
    header = kit.headers[0]
    assert [side.value for side in deduction.compared] == [
        "1190,00",
        "1200,00",
        "1440,00",
        "240,00",
    ]
    assert [side.value for side in vat.compared] == ["200,00", "198,33", "1190,00", "20 %"]
    assert [side.evidence for side in deduction.compared] == [
        header.total.evidence,
        None,
        header.subtotal.evidence,
        header.deduction.evidence,
    ]
    assert [side.evidence for side in vat.compared] == [
        header.vat.evidence,
        None,
        header.total.evidence,
        header.vat_rate.evidence,
    ]
    for item in (deduction, vat):
        assert [side.entity_id for side in item.compared] == [header.id, None, header.id, header.id]


@pytest.mark.parametrize(
    "total,expected", [("0.03", "0,01"), ("0.0299", "0,00"), ("-0.03", "-0,01")]
)
def test_vat_rounds_at_exact_half_kopeck_boundary(total: str, expected: str) -> None:
    """НДС округляется на точной границе половины копейки."""
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID].params["total_tolerance"] = "0"
    [item] = run_a01(act_document(subtotal=None, total=total, vat="1"), rules).findings
    assert item.compared[1].value == expected


@pytest.mark.parametrize("deduction", [None, "0"])
def test_absent_deduction_and_confirmed_zero_differ_in_evidence(
    deduction: str | None,
) -> None:
    """Отсутствие вычета и подтверждённый ноль различаются в основаниях."""
    kit = act_document(deduction=deduction, rate=None, vat=None)
    [item] = run_a01(kit).findings
    assert item.compared[1].value == "1440,00"
    assert [side.evidence for side in item.compared[2:]] == [
        kit.headers[0].subtotal.evidence,
        *([kit.headers[0].deduction.evidence] if deduction is not None else []),
    ]


@pytest.mark.parametrize("vat,expected_count", [("0", 0), ("1", 1)])
def test_explicit_exemption_checks_zero_without_rate_and_total(
    vat: str, expected_count: int
) -> None:
    """Явное освобождение проверяет ноль без ставки и итога."""
    kit = act_document(exempt=True, rate=None, vat=vat, total=None)
    findings = run_a01(kit).findings
    assert len(findings) == expected_count
    if expected_count:
        observed, expected = findings[0].compared
        assert observed.evidence == kit.headers[0].vat.evidence
        assert expected.value == "0,00"


@pytest.mark.parametrize(
    ("field", "remaining"),
    [
        ("subtotal", ["201,00"]),
        ("deduction", ["201,00"]),
        ("total", []),
        ("vat", ["1200,00"]),
        ("vat_rate", ["1200,00"]),
    ],
)
def test_unconfirmed_totals_even_with_value_do_not_join_comparison(
    field: str, remaining: list[str]
) -> None:
    """Неподтверждённые итоги даже со значением не участвуют в сравнении."""
    kit = act_document(deduction="250", vat="201")
    previous = getattr(kit.headers[0], field)
    kit = update_header(kit, **{field: ungrounded(previous.raw, previous.value)})
    assert [item.compared[0].value for item in run_a01(kit).findings] == remaining


@pytest.mark.parametrize("missing", ["absent", "ungrounded", "no-rows"])
def test_incomplete_row_sum_is_not_compared_with_total(missing: str) -> None:
    """Неполная сумма строк не сравнивается с итогом."""
    kit = act_document(gross=("100.00", None))
    if missing == "ungrounded":
        kit.act_rows[1].fact_amount = ungrounded("720.00", Decimal("720.00"))
    elif missing == "no-rows":
        kit.act_rows = []
    assert not run_a01(kit).findings


def test_row_sum_does_not_mix_documents_or_duplicate_item() -> None:
    """Сумма строк не смешивает документы и не дублирует позицию."""
    kit = act_document()
    other = act_document(kind="upd", name="another", gross=("500.00",), subtotal=None)
    documents = [*kit.documents, *other.documents]
    mixed = kit.model_copy(
        update={
            "documents": documents,
            "kit_id": kit_id_for(doc.doc_id for doc in documents),
            "segments": [*kit.segments, *other.segments],
            "headers": [*kit.headers, *other.headers],
            "act_rows": [other.act_rows[0], *kit.act_rows, kit.act_rows[0]],
        }
    )
    assert not run_a01(mixed).findings


def test_sum_of_totals_keeps_digits_beyond_context_precision() -> None:
    """Сумма итогов сохраняет цифры за пределами точности контекста."""
    kit = act_document(gross=("100.01" + "0" * 28 + "1", "0"), subtotal="100", total=None)

    with localcontext(prec=28):
        [item] = run_a01(kit).findings

    assert item.compared[1].value == "100,01" + "0" * 28 + "1"


def test_row_evidence_from_other_document_makes_sum_unconfirmed() -> None:
    """Основание строки из другого документа делает сумму неподтверждённой."""
    kit = act_document(subtotal="1400", total=None)
    other = act_document(name="foreign")
    kit.act_rows[0].fact_amount = other.act_rows[0].fact_amount
    kit.documents.extend(other.documents)
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)

    assert not run_a01(kit).findings


def test_sum_limited_to_header_pages_even_in_one_file() -> None:
    """Сумма ограничена страницами шапки даже в одном файле."""
    kit = act_document(subtotal="700", total=None, last_row_on_next_page=True)

    [item] = run_a01(kit).findings

    assert item.compared[1].value == "720,00"
    assert [side.entity_id for side in item.compared[2:]] == [kit.act_rows[0].id]

    kit.act_rows[1].page_from = 1
    assert not run_a01(kit).findings


def test_overlapping_headers_do_not_get_ambiguous_row_sum() -> None:
    """Пересекающиеся шапки не получают неоднозначную сумму строк."""
    kit = act_document(subtotal="1400", total=None)
    header = kit.headers[0]
    kit.headers.append(
        header.model_copy(update={"kind": "upd", "id": f"header:{header.doc_id}:upd"})
    )

    assert not run_a01(kit).findings


def test_rate_without_exemption_quote_is_not_replaced_by_zero() -> None:
    """Ставка без цитаты об освобождении не заменяется нулём."""
    assert not run_a01(act_document(rate=None, vat="1")).findings


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_negative_deduction_does_not_increase_total_or_block_vat_check(mode: str) -> None:
    """Отрицательный вычет не увеличивает итог и не мешает проверке НДС."""
    kit = act_document(deduction="-240.00", vat="201.00")
    result = run_a01(kit, RULES_ON if mode == "on" else rules_silent())
    [item] = result.findings if mode == "on" else result.silent
    assert item.compared[0].evidence == kit.headers[0].vat.evidence
    assert item.compared[1].value == "200,00"


@pytest.mark.parametrize(("vat", "count"), [("0", 0), ("0.01", 0), ("0.02", 1)])
def test_quote_with_amount_and_exemption_keeps_tolerance(vat: str, count: int) -> None:
    """Цитата с суммой и освобождением сохраняет допуск."""
    quote = f"НДС не облагается: {vat.replace('.', ',')}"
    kit = act_document(vat_quote=quote, rate=None, vat=vat, total=None)
    findings = run_a01(kit).findings
    assert len(findings) == count
    if count:
        evidence = findings[0].compared[0].evidence
        assert evidence is not None and evidence.quote == quote


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("quote", "mismatch"),
    [
        ("НДС не облагается: 1,00", True),
        ("Сумма НДС 1,00. НДС не облагается.", True),
        ("Сумма НДС 1,00", False),
        ("Монтаж НДС не облагается. НДС за доставку 1,00", False),
        ("НДС не облагается: 2,00", False),
    ],
)
def test_exemption_linked_to_vat_amount_in_quote(quote: str, mismatch: bool, mode: str) -> None:
    """Освобождение связано с суммой НДС в цитате."""
    kit = act_document(rate=None, vat="1.00", vat_quote=quote)
    result = run_a01(kit, RULES_ON if mode == "on" else rules_silent())
    items = result.findings if mode == "on" else result.silent
    assert len(items) == int(mismatch)
    if mismatch:
        observed, expected = items[0].compared
        assert observed.evidence == kit.headers[0].vat.evidence
        assert observed.entity_id == kit.headers[0].id
        assert (observed.value, expected.value) == ("1,00", "0,00")


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_vlm_without_lines_in_sum_evidence_moves_finding_to_manual(mode: str) -> None:
    """VLM без строк в основании суммы переносит замечание в ручную проверку."""
    kit = act_document(subtotal="1400", total=None)
    field = kit.act_rows[0].fact_amount
    assert field.evidence is not None
    image = field.evidence.model_copy(update={"channel": "vlm", "line_ids": []})
    kit.act_rows[0].fact_amount = field.model_copy(update={"evidence": image})
    rules = RULES_ON if mode == "on" else rules_silent()
    result = run_a01(kit, rules)
    [item] = result.findings if mode == "on" else result.silent
    assert item.bucket == "manual"
    assert item.compared[2].evidence == image


def test_upd_total_equals_net_sum_plus_vat() -> None:
    """В УПД «всего» без налога, итог к оплате = без налога + НДС, вычета нет: записи нет."""
    kit = act_document(
        kind="upd",
        gross=("720.00", "720.00"),
        subtotal="1200.00",
        deduction=None,
        total="1440.00",
        vat="240.00",
    )
    assert not run_a01(kit).findings


def test_upd_total_neither_net_nor_with_vat_gives_finding() -> None:
    """Итог к оплате не равен ни сумме без налога, ни сумме с НДС: запись есть."""
    kit = act_document(
        kind="upd",
        gross=("720.00", "720.00"),
        subtotal="1200.00",
        deduction=None,
        total="1450.00",
        vat="240.00",
    )
    assert any("Итого к оплате" in f.message for f in run_a01(kit).findings)


def test_deduction_with_vat_does_not_hide_wrong_total() -> None:
    """С вычетом прибавка НДС не применяется: итог, равный «всего − вычет + НДС», даёт запись."""
    kit = act_document(subtotal="1440.00", deduction="240.00", total="1400.00", vat="200.00")
    assert any("Итого к оплате" in f.message for f in run_a01(kit).findings)


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("gross", "net", "column"),
    [
        (("720.00", "720.00"), ("600.00", "600.00"), None),
        (("720.00", "719.98"), ("600.00", "600.00"), "fact_amount"),
        (("720.00", "720.00"), ("600.00", "599.98"), "fact_amount_net"),
        (("720.00", None), ("600.00", "599.98"), "fact_amount_net"),
        (("720.00", "719.98"), ("600.00", None), "fact_amount"),
        (("720.00", "719.99"), ("600.00", "599.99"), None),
    ],
)
def test_upd_reconciles_tax_columns_independently(gross, net, column, mode) -> None:
    """Полная колонка сверяется со своим итогом и сохраняет обе цитаты строк."""
    kit = act_document(
        kind="upd",
        gross=gross,
        net=net,
        subtotal="1200.00",
        deduction=None,
        total="1440.00",
        vat="240.00",
        price=None,
    )
    rules = RULES_ON if mode == "on" else rules_silent()
    ids = []
    for _ in range(2):
        result = run_a01(kit, rules=rules)
        records = result.findings if mode == "on" else result.silent
        assert not (result.silent if mode == "on" else result.findings)
        if column is None:
            assert records == []
        else:
            [record] = records
            [header] = kit.headers
            printed = header.total if column == "fact_amount" else header.subtotal
            assert record.compared[0].evidence == printed.evidence
            expected = {row.id: getattr(row, column).evidence for row in kit.act_rows}
            assert {side.entity_id: side.evidence for side in record.compared[2:]} == expected
        ids.append([record.id for record in records])
        kit.act_rows.reverse()
    assert ids[0] == ids[1]


@pytest.mark.parametrize("mode", ["on", "silent"])
def test_act_cannot_add_vat_to_subtotal_without_deduction(mode) -> None:
    """Итог акта уже включает НДС, поэтому повторное добавление даёт запись."""
    kit = act_document(
        gross=("600.00", "600.00"),
        subtotal="1200.00",
        deduction=None,
        total="1440.00",
        vat="240.00",
    )
    result = run_a01(kit, rules=RULES_ON if mode == "on" else rules_silent())
    [finding] = result.findings if mode == "on" else result.silent
    assert finding.compared[0].evidence == kit.headers[0].total.evidence
    assert finding.compared[2].evidence == kit.headers[0].subtotal.evidence


def test_upd_does_not_count_one_net_cell_as_gross() -> None:
    """Повторно прочитанная ячейка нетто не считается отдельной колонкой с НДС."""
    kit = act_document(
        kind="upd",
        gross=("720.00", "720.00"),
        subtotal="1200.00",
        deduction=None,
        total="1440.00",
        vat="240.00",
    )
    first = kit.act_rows[0]
    assert first.fact_amount_net is not None
    first.fact_amount = first.fact_amount_net
    assert run_a01(kit).findings == []


def test_explicit_net_subtotal_with_wrong_payable_uses_net_and_vat() -> None:
    """Явная подпись нетто задаёт базу даже при ошибочном значении к оплате."""
    kit = act_document(
        kind="upd",
        gross=(None, None),
        subtotal="1200.00",
        subtotal_quote="Всего без НДС 1200.00",
        deduction=None,
        total="1200.00",
        rate=None,
        vat="240.00",
    )
    [finding] = run_a01(kit).findings
    [header] = kit.headers
    assert [side.evidence for side in finding.compared] == [
        header.total.evidence,
        None,
        header.subtotal.evidence,
        header.vat.evidence,
    ]


def test_explicit_gross_subtotal_is_not_reclassified_by_header_arithmetic() -> None:
    """Явный итог с НДС не становится нетто из-за совпадения суммы после повторного налога."""
    kit = act_document(
        kind="upd",
        gross=(),
        subtotal="1200.00",
        subtotal_quote="Всего с НДС 1200.00",
        deduction=None,
        total="1440.00",
        rate=None,
        vat="240.00",
    )
    [finding] = run_a01(kit).findings
    [header] = kit.headers
    assert finding.compared[0].evidence == header.total.evidence
    assert finding.compared[2].evidence == header.subtotal.evidence


@pytest.mark.parametrize(
    ("label", "payable", "include_tax"),
    [
        ("Всего (без НДС)", "1200.00", True),
        ("Итого, без учёта НДС", "1200.00", True),
        ("Всего (с НДС)", "1440.00", False),
        ("Итого: включая НДС", "1440.00", False),
        ("Всего с налогом", "1440.00", False),
    ],
)
def test_upd_tax_label_with_punctuation_overrides_coincidence(label, payable, include_tax):
    """Знаки препинания не отменяют явную подпись налоговой базы."""
    kit = act_document(
        kind="upd",
        gross=(),
        subtotal="1200.00",
        subtotal_quote=f"{label} 1200.00",
        deduction=None,
        total=payable,
        rate=None,
        vat="240.00",
    )
    [header] = kit.headers
    [finding] = run_a01(kit).findings
    assert finding.compared[0].evidence == header.total.evidence
    evidence = [side.evidence for side in finding.compared]
    assert header.subtotal.evidence in evidence
    assert (header.vat.evidence in evidence) == include_tax


def test_upd_confirmed_zero_deduction_keeps_separate_tax_columns():
    """Явный нулевой вычет не меняет базы сумм УПД."""
    kit = act_document(
        kind="upd",
        subtotal="1200.00",
        subtotal_quote="Всего без НДС 1200.00",
        deduction="0.00",
        total="1440.00",
        vat="240.00",
    )
    assert run_a01(kit).findings == []


def test_upd_zero_deduction_preserves_tax_evidence_on_mismatch():
    """Ошибка к оплате показывает и налог, и подтверждённый нулевой вычет."""
    kit = act_document(
        kind="upd",
        gross=(),
        subtotal="1200.00",
        subtotal_quote="Всего без НДС 1200.00",
        deduction="0.00",
        total="1200.00",
        rate=None,
        vat="240.00",
    )
    [header] = kit.headers
    [finding] = run_a01(kit).findings
    assert [side.evidence for side in finding.compared] == [
        header.total.evidence,
        None,
        header.subtotal.evidence,
        header.vat.evidence,
        header.deduction.evidence,
    ]
