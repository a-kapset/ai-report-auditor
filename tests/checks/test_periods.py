"""Проверки периодов по синтетическим комплектам через штатный реестр."""

from datetime import date
from pathlib import Path
from typing import Literal

import pytest

from auditor import checks
from auditor.checks.registry import REGISTRY
from auditor.config import RuleConfig, load_rules
from auditor.models import (
    DateRange,
    DocHeader,
    Kit,
    KitMeta,
    ParsedDocument,
    PrimaryDoc,
    PrimaryKind,
    ReportSection,
    Sourced,
    kit_id_for,
)
from tests.factories import (
    absent,
    found,
    make_header,
    make_parsed_doc,
    quoted,
    rules_silent,
    ungrounded,
)

C01 = "C01_periods"
C02 = "C02_payment_windows"
NOVEMBER = DateRange(start=date(2026, 11, 1), end=date(2026, 11, 30))
OCTOBER = DateRange(start=date(2026, 10, 1), end=date(2026, 10, 31))
DECEMBER = DateRange(start=date(2026, 12, 1), end=date(2026, 12, 31))
SHORT_RANGE = DateRange(start=date(2026, 11, 5), end=date(2026, 11, 9))
OVERLAP = DateRange(start=date(2026, 10, 28), end=date(2026, 11, 3))
RULES_ON = Path("tests/fixtures/rules_on.yaml")
type Payment = Literal["advance", "salary", "tax", "contributions", "supplier", "other"]
type Mode = Literal["on", "silent", "off"]


def span_text(period: DateRange) -> str:
    """Возвращает синтетическую подпись периода для текстового слоя."""
    return f"{period.start:%d.%m.%Y}–{period.end:%d.%m.%Y}"


def period_kit(period: DateRange = NOVEMBER) -> Kit:
    """Создаёт комплект с отчётным периодом и собственной цитатой."""
    title = f"Период отчёта {span_text(period)}"
    doc = make_parsed_doc([title], name="synthetic-period-report.pdf")
    return Kit(
        kit_id=kit_id_for([doc.doc_id]),
        documents=[doc],
        segments=[],
        meta=KitMeta(
            period=quoted(doc, period, title), regulation_edition="new", event_window=None
        ),
        headers=[],
        work_items=[],
        act_rows=[],
        fin_rows=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=[],
        links=[],
    )


def attach(kit: Kit, name: str, lines: list[str]) -> ParsedDocument:
    """Добавляет синтетический документ, сохраняя идентификатор всего комплекта."""
    doc = make_parsed_doc([name, *lines], name=f"{name}.pdf")
    kit.documents.append(doc)
    kit.kit_id = kit_id_for(item.doc_id for item in kit.documents)
    return doc


def read_period(doc: ParsedDocument, value: DateRange | None) -> Sourced[DateRange]:
    """Подтверждает заданный период по его строке в синтетическом документе."""
    return quoted(doc, value, span_text(value)) if value is not None else absent()


def add_header(
    kit: Kit,
    kind: str,
    issued: date | None = None,
    *,
    period: DateRange | None = None,
    factual: DateRange | None = None,
) -> DocHeader:
    """Добавляет шапку с раздельными датой и периодами."""
    name = f"Шапка {kind} {len(kit.headers) + 1}"
    values = [span_text(item) for item in (period, factual) if item is not None]
    if issued is not None:
        values.append(f"Дата документа {issued:%d.%m.%Y}")
    doc = attach(kit, name, values)
    header = make_header(
        kind,
        id=f"header:{doc.doc_id}:1",
        doc_id=doc.doc_id,
        evidence=found(doc, name),
        doc_date=quoted(doc, issued, f"Дата документа {issued:%d.%m.%Y}") if issued else absent(),
        contract_number=absent(),
        contract_date=absent(),
        number=absent(),
        period=read_period(doc, period),
        fact_period=read_period(doc, factual),
    )
    header.total = absent()
    kit.headers.append(header)
    return header


def add_primary(
    kit: Kit,
    kind: PrimaryKind,
    issued: date | None = None,
    *,
    periods: tuple[DateRange, ...] = (),
    purpose: str | None = None,
    payment_kind: Payment | None = None,
) -> PrimaryDoc:
    """Добавляет первичку с указанными в её тексте реквизитами."""
    name = f"Первичка {kind} {len(kit.primary_docs) + 1}"
    lines = [span_text(item) for item in periods]
    if issued is not None:
        lines.append(f"Дата документа {issued:%d.%m.%Y}")
    if purpose is not None:
        lines.append(purpose)
    doc = attach(kit, name, lines)
    item = PrimaryDoc(
        id=f"primary:{doc.doc_id}:1",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(doc, name),
        kind=kind,
        number=absent(),
        doc_date=quoted(doc, issued, f"Дата документа {issued:%d.%m.%Y}") if issued else absent(),
        amount=absent(),
        counterparty=absent(),
        inn=absent(),
        periods=[read_period(doc, value) for value in periods],
        purpose=quoted(doc, purpose, purpose) if purpose else absent(),
        payment_kind=payment_kind,
        refs=[],
    )
    kit.primary_docs.append(item)
    return item


def add_section(kit: Kit, periods: tuple[DateRange, ...]) -> ReportSection:
    """Добавляет раздел СО, сохраняя цитаты каждого упоминания."""
    title = "Выполнение услуг"
    doc = attach(kit, title, [span_text(item) for item in periods])
    section = ReportSection(
        id=f"section:{doc.doc_id}:1",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(doc, title),
        tz_number=absent(),
        title=quoted(doc, title, title),
        claims=[],
        period_mentions=[read_period(doc, value) for value in periods],
        figure_ids=[],
    )
    kit.sections.append(section)
    return section


def evaluate(kit: Kit, check_id: str, *, mode: Mode = "on", **params: int) -> checks.CheckResult:
    """Запускает сценарий через настоящий реестр с настройками выбранного правила."""
    rules = load_rules(RULES_ON) if mode != "silent" else rules_silent()
    selected = rules.checks.get(check_id, RuleConfig(mode=mode, severity="medium"))
    if mode == "off":
        selected = RuleConfig(mode="off")
    selected.params.update(params)
    rules.checks = {name: RuleConfig(mode="off") for name in REGISTRY}
    rules.checks[check_id] = selected
    return checks.run(kit, rules)


@pytest.mark.parametrize(
    ("kind", "issued", "periods"),
    [
        ("act", date(2026, 12, 5), ()),
        ("act", date(2026, 12, 5), (NOVEMBER,)),
        ("invoice", date(2026, 11, 29), ()),
    ],
)
def test_c01_primary_date_alone_is_not_a_reporting_period(
    kind: PrimaryKind,
    issued: date,
    periods: tuple[DateRange, ...],
) -> None:
    """Дата первички сама по себе не означает названный период."""
    kit = period_kit()
    add_primary(kit, kind, issued, periods=periods)
    result = evaluate(kit, C01)
    assert not result.findings and not result.skipped


@pytest.mark.parametrize(
    ("kind", "bucket"),
    [
        ("act", "manual"),
        ("invoice", "manual"),
        ("timesheet", "findings"),
        ("payment_order", "manual"),
    ],
)
def test_c01_primary_period_keeps_the_document_quote_and_id(
    kind: PrimaryKind,
    bucket: str,
) -> None:
    """Чужой месяц сверяется по цитате первички и цитате периода комплекта."""
    kit = period_kit()
    item = add_primary(kit, kind, date(2026, 11, 20), periods=(OCTOBER,))
    [finding] = evaluate(kit, C01).findings
    assert finding.bucket == bucket and finding.severity == "medium"
    assert "период" in finding.message.lower()
    assert finding.id and finding.check_id == C01
    assert [side.evidence for side in finding.compared] == [
        item.periods[0].evidence,
        kit.meta.period.evidence,
    ]
    assert [side.entity_id for side in finding.compared] == [item.id, None]


@pytest.mark.parametrize(("day", "expected"), [(29, 1), (30, 0), (1, 0)])
def test_c01_contractor_invoice_date_uses_inclusive_report_end(day: int, expected: int) -> None:
    """Счёт исполнителя может быть датирован концом периода или позднее."""
    kit = period_kit()
    invoice = add_header(kit, "invoice", date(2026, 12 if day == 1 else 11, day))
    result = evaluate(kit, C01)
    assert not result.skipped and len(result.findings) == expected
    if result.findings:
        [finding] = result.findings
        assert "раньше" in finding.message and finding.bucket == "findings"
        assert finding.compared[0].evidence == invoice.doc_date.evidence
        assert finding.compared[0].entity_id == invoice.id


@pytest.mark.parametrize("kind", ["invoice", "act", "upd", "content_report", "fin_report"])
def test_c01_accepts_matching_header_period_and_checks_named_conflict(kind: str) -> None:
    """Названный период проверяется у всех шапок независимо от даты подписания."""
    kit = period_kit()
    header = add_header(kit, kind, date(2026, 12, 5), period=OCTOBER)
    [finding] = evaluate(kit, C01).findings
    assert finding.compared[0].evidence == header.period.evidence
    assert finding.bucket == "findings"
    same = period_kit()
    add_header(same, kind, date(2026, 12, 5), period=NOVEMBER)
    assert evaluate(same, C01).findings == []


@pytest.mark.parametrize(
    ("period", "bucket"), [(OCTOBER, "findings"), (OVERLAP, "manual"), (SHORT_RANGE, None)]
)
@pytest.mark.parametrize("kind", ["act", "upd"])
def test_c01_factual_service_period_checks_containment(
    kind: str,
    period: DateRange,
    bucket: str | None,
) -> None:
    """Срок услуг может быть частью отчётного периода, частичный выход требует сверки."""
    kit = period_kit()
    header = add_header(kit, kind, factual=period)
    result = evaluate(kit, C01)
    assert not result.skipped
    if bucket is None:
        assert result.findings == []
    else:
        [finding] = result.findings
        assert finding.bucket == bucket
        assert finding.compared[0].evidence == header.fact_period.evidence


def test_c01_separate_section_mentions_check_year_and_ignore_repeats() -> None:
    """Ноябрь другого года отличается, одинаковое упоминание не дублируется."""
    previous = DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30))
    kit = period_kit()
    section = add_section(kit, (NOVEMBER, previous))
    section.period_mentions.append(section.period_mentions[-1].model_copy())
    [finding] = evaluate(kit, C01).findings
    assert finding.compared[0].entity_id == section.id
    assert finding.compared[0].evidence == section.period_mentions[1].evidence
    assert finding.bucket == "findings"


@pytest.mark.parametrize("issue", ["date", "period", "foreign", "empty_quote"])
def test_c01_ignores_unverified_operands(issue: str) -> None:
    """Неподтверждённое значение и чужое основание не дают записи."""
    kit = period_kit()
    header = add_header(
        kit, "invoice", date(2026, 11, 1) if issue == "date" else None, period=OCTOBER
    )
    if issue == "date":
        header.doc_date = ungrounded("01.11.2026", date(2026, 11, 1))
        header.period = absent()
    elif issue == "period":
        header.period = ungrounded("за октябрь", OCTOBER)
    else:
        assert header.period.evidence is not None
        if issue == "foreign":
            header.period.evidence.doc_id = kit.documents[0].doc_id
        else:
            header.period.evidence.quote = " "
    result = evaluate(kit, C01)
    assert not result.findings and not result.skipped


def test_c01_missing_period_is_a_registry_skip() -> None:
    """Без отчётного периода реестр сообщает причину пропуска."""
    kit = period_kit()
    kit.meta.period = absent()
    add_header(kit, "invoice", date(2026, 11, 29))
    result = evaluate(kit, C01)
    [skip] = result.skipped
    assert skip.check_id == C01 and "период" in skip.reason
    assert not result.findings


def test_c01_vlm_without_lines_preserves_citation_in_manual_bucket() -> None:
    """Цитата VLM с рамкой и без строк направляется на ручную сверку."""
    kit = period_kit()
    header = add_header(kit, "invoice", period=OCTOBER)
    evidence = header.period.evidence
    assert evidence is not None and evidence.bbox is not None
    evidence.channel = "vlm"
    evidence.line_ids = []
    [finding] = evaluate(kit, C01).findings
    assert finding.bucket == "manual" and finding.compared[0].evidence == evidence


PURPOSES: dict[Payment, str] = {
    "advance": "Аванс по зарплате",
    "salary": "Окончательный расчёт зарплаты",
    "tax": "Перечисление налога",
    "contributions": "Страховые взносы",
}


@pytest.mark.parametrize(
    ("kind", "month", "day", "outside"),
    [
        ("advance", 11, 10, True),
        ("advance", 11, 15, True),
        ("advance", 11, 16, False),
        ("advance", 11, 25, False),
        ("advance", 11, 30, False),
        ("advance", 12, 1, True),
        ("salary", 11, 30, True),
        ("salary", 12, 1, False),
        ("salary", 12, 10, False),
        ("salary", 12, 15, False),
        ("salary", 12, 16, True),
        ("salary", 12, 23, True),
        ("tax", 11, 30, True),
        ("tax", 12, 1, False),
        ("tax", 12, 23, False),
        ("tax", 12, 28, False),
        ("tax", 12, 29, True),
        ("contributions", 11, 30, True),
        ("contributions", 12, 1, False),
        ("contributions", 12, 23, False),
        ("contributions", 12, 28, False),
        ("contributions", 12, 29, True),
    ],
)
def test_c02_windows_have_inclusive_boundaries(
    kind: Payment,
    month: int,
    day: int,
    outside: bool,
) -> None:
    """Границы зарплатных и налоговых окон включительны."""
    kit = period_kit()
    payment = add_primary(
        kit,
        "payment_order",
        date(2026, month, day),
        purpose=PURPOSES[kind],
        payment_kind=kind,
    )
    result = evaluate(kit, C02)
    assert not result.skipped and len(result.findings) == int(outside)
    if outside:
        [finding] = result.findings
        assert finding.bucket == "manual" and finding.severity == "medium"
        assert "вне окна" in finding.message.lower()
        assert [side.entity_id for side in finding.compared] == [payment.id, None]
        assert [side.evidence for side in finding.compared] == [
            payment.doc_date.evidence,
            kit.meta.period.evidence,
        ]


@pytest.mark.parametrize(
    ("report", "kind", "issued", "outside"),
    [
        (DECEMBER, "salary", date(2027, 1, 1), False),
        (DECEMBER, "tax", date(2027, 1, 28), False),
        (DECEMBER, "tax", date(2026, 1, 28), True),
        (DECEMBER, "contributions", date(2027, 1, 29), True),
        (
            DateRange(start=date(2027, 2, 1), end=date(2027, 2, 28)),
            "advance",
            date(2027, 2, 28),
            False,
        ),
        (
            DateRange(start=date(2028, 2, 1), end=date(2028, 2, 29)),
            "advance",
            date(2028, 2, 29),
            False,
        ),
        (
            DateRange(start=date(2028, 2, 1), end=date(2028, 2, 29)),
            "salary",
            date(2028, 2, 29),
            True,
        ),
    ],
)
def test_c02_uses_calendar_months_and_years(
    report: DateRange,
    kind: Payment,
    issued: date,
    outside: bool,
) -> None:
    """Переход года и последний день февраля берутся из календаря."""
    kit = period_kit(report)
    add_primary(kit, "payment_order", issued, purpose=PURPOSES[kind], payment_kind=kind)
    result = evaluate(kit, C02)
    assert not result.skipped and len(result.findings) == int(outside)


@pytest.mark.parametrize(
    ("periods", "issued", "conflicts"),
    [
        ((NOVEMBER,), date(2026, 11, 1), 0),
        ((OCTOBER,), date(2026, 12, 10), 1),
        ((OCTOBER,), date(2026, 11, 1), 1),
        ((NOVEMBER, OCTOBER), date(2026, 11, 1), 1),
    ],
)
def test_c02_leaves_confirmed_named_month_to_c01(
    periods: tuple[DateRange, ...],
    issued: date,
    conflicts: int,
) -> None:
    """Названный месяц важнее даты и даёт максимум одну запись о каждом периоде."""
    kit = period_kit()
    add_primary(
        kit,
        "payment_order",
        issued,
        periods=periods,
        purpose="Перечисление зарплаты",
        payment_kind="salary",
    )
    by_period = evaluate(kit, C01)
    by_date = evaluate(kit, C02)
    assert not by_date.skipped and not by_date.findings
    assert len(by_period.findings) == conflicts
    assert all(finding.bucket == "manual" for finding in by_period.findings)


@pytest.mark.parametrize(
    "issue",
    [
        "supplier",
        "unknown",
        "absent_date",
        "ungrounded_date",
        "foreign_date",
        "foreign_purpose",
        "absent_purpose",
        "not_payment",
        "supplier_advance",
        "multimonth",
    ],
)
def test_c02_requires_grounds_for_a_payroll_window(issue: str) -> None:
    """Окна не применяются к постороннему назначению или неполным данным."""
    month = DateRange(start=OCTOBER.start, end=NOVEMBER.end) if issue == "multimonth" else NOVEMBER
    kit = period_kit(month)
    kinds: dict[str, Payment | None] = {
        "supplier": "supplier",
        "unknown": None,
        "supplier_advance": "advance",
    }
    kind = kinds.get(issue, "salary")
    payment = add_primary(
        kit,
        "invoice" if issue == "not_payment" else "payment_order",
        None if issue == "absent_date" else date(2026, 11, 10),
        purpose={"supplier_advance": "Аванс поставщику по счёту", "absent_purpose": None}.get(
            issue,
            "Оплата услуг и расчёт зарплаты",
        ),
        payment_kind=kind,
    )
    if issue == "ungrounded_date":
        payment.doc_date = ungrounded("10.11.2026", date(2026, 11, 10))
    if issue in {"foreign_date", "foreign_purpose"}:
        field = payment.doc_date if issue == "foreign_date" else payment.purpose
        assert field.evidence is not None
        field.evidence.doc_id = kit.documents[0].doc_id
    result = evaluate(kit, C02)
    assert not result.findings and not result.skipped


@pytest.mark.parametrize(
    ("purpose", "issued", "conflict"),
    [
        ("Зарплата за ноябрь", date(2026, 11, 10), False),
        ("Зарплата ЗА НОЯБРЬ 2026 г.", date(2026, 11, 10), False),
        ("Зарплата за октябрь", date(2026, 12, 10), True),
        ("Зарплата за октябрь 2026", date(2026, 11, 10), True),
        ("Зарплата за ноябрь 2025 года", date(2026, 12, 10), True),
        ("Зарплата за октябрь", None, True),
    ],
)
def test_named_month_in_verified_purpose_without_periods(
    purpose: str, issued: date | None, conflict: bool
) -> None:
    """Явный месяц в подтверждённом назначении важнее окна даже без periods."""
    kit = period_kit()
    item = add_primary(kit, "payment_order", issued, purpose=purpose, payment_kind="salary")
    before = kit.model_dump()
    by_month, by_window = evaluate(kit, C01), evaluate(kit, C02)
    assert not by_month.skipped and not by_window.skipped
    assert not by_window.findings
    assert len(by_month.findings) == int(conflict)
    if conflict:
        [finding] = by_month.findings
        assert finding.bucket == "manual"
        assert finding.compared[0].entity_id == item.id
        assert finding.compared[0].evidence == item.purpose.evidence
        assert finding.compared[1].evidence == kit.meta.period.evidence
    assert kit.model_dump() == before


@pytest.mark.parametrize(
    "as_text",
    [
        "Зарплата и чай",
        "Зарплата за чай",
        "Зарплата за ноябр",
        "Зарплата за ноябрь и декабрь",
        "Зарплата за ноябрь–декабрь 2026",
        "Зарплата за ноябрь 25",
        "Зарплата за ноябрь 2026 и за октябрь 2026",
    ],
)
def test_c02_without_unambiguous_month_keeps_manual_date_review(as_text: str) -> None:
    """Неточное слово или несколько месяцев не позволяют отменить проверку окна."""
    kit = period_kit()
    add_primary(kit, "payment_order", date(2026, 11, 10), purpose=as_text, payment_kind="salary")
    assert evaluate(kit, C01).findings == []
    [review] = evaluate(kit, C02).findings
    assert review.bucket == "manual"


@pytest.mark.parametrize("case", ["foreign", "ungrounded", "quote", "structured"])
def test_purpose_fallback_needs_own_evidence_and_empty_periods(case: str) -> None:
    """Запасной разбор не заменяет извлечённый период и не создаёт основание."""
    kit = period_kit()
    item = add_primary(
        kit,
        "payment_order",
        date(2026, 12, 10),
        periods=(NOVEMBER,) if case == "structured" else (),
        purpose="Зарплата за октябрь",
        payment_kind="salary",
    )
    assert item.purpose.evidence is not None
    if case == "foreign":
        item.purpose.evidence.doc_id = kit.documents[0].doc_id
    elif case == "ungrounded":
        item.purpose = ungrounded("за октябрь", "Зарплата за октябрь")
    elif case == "quote":
        item.purpose.evidence.quote = "Зарплата за ноябрь"
    assert not evaluate(kit, C01).findings
    assert not evaluate(kit, C02).findings


def test_c02_window_settings_are_used_and_unconfirmed_period_does_not_override_them() -> None:
    """Допуск окна берётся из настроек, неподтверждённый месяц его не гасит."""
    kit = period_kit()
    payment = add_primary(
        kit,
        "payment_order",
        date(2026, 11, 15),
        purpose=PURPOSES["advance"],
        payment_kind="advance",
    )
    payment.periods = [ungrounded("за ноябрь", NOVEMBER)]
    assert len(evaluate(kit, C02).findings) == 1
    assert evaluate(kit, C02, advance_start_day=15).findings == []


@pytest.mark.parametrize("check_id", [C01, C02])
def test_period_checks_use_project_modes(check_id: str) -> None:
    """Включение и молчаливый запуск дают одну и ту же запись в своих списках."""
    assert load_rules(RULES_ON).checks[check_id].mode == "on"
    assert rules_silent().checks[check_id].mode == "silent"
    kit = period_kit()
    if check_id == C01:
        add_header(kit, "invoice", date(2026, 11, 29))
    else:
        add_primary(
            kit,
            "payment_order",
            date(2026, 11, 10),
            purpose=PURPOSES["advance"],
            payment_kind="advance",
        )
    active = evaluate(kit, check_id)
    silent = evaluate(kit, check_id, mode="silent")
    off = evaluate(kit, check_id, mode="off")
    [finding] = active.findings
    assert finding.bucket == ("findings" if check_id == C01 else "manual")
    assert not active.silent and not active.skipped
    assert silent.silent == [finding] and not silent.findings and not silent.skipped
    assert not off.findings and not off.silent and not off.skipped


def test_c02_without_primary_has_own_skip_and_does_not_prevent_c01() -> None:
    """Шапка без первички достаточна для C01, а реестр объясняет пропуск C02."""
    kit = period_kit()
    add_header(kit, "invoice", date(2026, 11, 29))
    assert len(evaluate(kit, C01).findings) == 1
    [skip] = evaluate(kit, C02).skipped
    assert skip.check_id == C02 and "первич" in skip.reason


@pytest.mark.parametrize("name", ["kit_min.json", "kit_err.json"])
def test_shared_fixtures_have_consistent_dates_for_period_rules(name: str) -> None:
    """Общие комплекты различаются суммой, а счёт выставлен в конце периода."""
    kit = Kit.model_validate_json((RULES_ON.parent / name).read_bytes())
    for check_id in (C01, C02):
        result = evaluate(kit, check_id)
        assert not result.findings and not result.skipped


@pytest.mark.parametrize("bucket", ["findings", "manual"])
def test_c02_list_comes_from_rule_setting(bucket: Literal["findings", "manual"]) -> None:
    """Список записи C02 задаёт настройка правила, а не код проверки."""
    kit = period_kit()
    add_primary(
        kit,
        "payment_order",
        date(2026, 12, 29),
        purpose=PURPOSES["tax"],
        payment_kind="tax",
    )
    rules = load_rules(RULES_ON)
    rules.checks = {name: RuleConfig(mode="off") for name in REGISTRY}
    rules.checks[C02] = RuleConfig(mode="on", severity="medium", bucket=bucket)

    [finding] = checks.run(kit, rules).findings

    assert finding.bucket == bucket
