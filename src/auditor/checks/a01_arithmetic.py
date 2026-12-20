"""Арифметика акта, УПД, калькуляции, финансового отчёта и бухгалтерской справки.

Строка калькуляции получает одну сверку. Цена и количество задают обычный
расчёт. При отсутствии обеих колонок стоимость сверяется со ставкой и часами.
Так два представления расчёта дают максимум одно замечание по строке.

В справке сверяются отдельные строки. Для сверки с финансовой таблицей
используется подтверждённый итог справки с НДС. Для самостоятельного сложения
строк нужны подтверждение полноты извлечения и указание налоговой базы строк.
"""

import re
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Literal

from auditor.checks.registry import check, fingerprint
from auditor.checks.row_links import document_amount as _document_value
from auditor.checks.row_links import round_kopecks as _round_kopecks
from auditor.checks.row_links import sum_money as _sum_money
from auditor.checks.row_links import (
    upd_gross_field,
    upd_net_totals,
    upd_subtotal_basis,
    upd_without_deduction,
)
from auditor.config import RuleParams
from auditor.models import (
    ActRow,
    Compared,
    DocHeader,
    DocRef,
    Evidence,
    Finding,
    FinTableRow,
    Kit,
    LaborStatement,
    Link,
    PrimaryDoc,
    Sourced,
)

_CHECK_ID = "A01_arithmetic"
_KOPECK = Decimal("0.01")
type _FinanceColumn = Literal["fact_amount", "accepted_amount"]


@check(
    id=_CHECK_ID,
    type="A",
    optional=[
        "act",
        "upd",
        "act_rows",
        "work_items",
        "fin_report",
        "fin_rows",
        "labor_statements",
        "primary_docs",
        "links",
    ],
)
def arithmetic(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет строки и итоги документов, вычеты, НДС и связанные со справками затраты ФО.

    Для акта и УПД используются фактическое количество и цена. Выделенная
    стоимость без налога имеет приоритет, даже если остаётся неподтверждённой.

    Args:
        kit: Комплект с актом или УПД, калькуляцией, ФО, справками и связями.
        params: `line_tolerance` задаёт допуск строки, `total_tolerance` допуск
            итогов. Оба допуска включительны и по умолчанию равны 0,01.

    Returns:
        Замечания по строкам и итогам с подтверждёнными расхождениями.

    Raises:
        ValueError: Допуск задан некорректной строкой, неподдерживаемым типом,
            отрицательным либо неконечным числом.
    """
    line_tolerance = _read_tolerance(params.get("line_tolerance", _KOPECK), "строки")
    total_tolerance = _read_tolerance(params.get("total_tolerance", _KOPECK), "итогов")
    findings = []
    for row in sorted(kit.act_rows, key=lambda item: item.id):
        amount_field = row.fact_amount_net
        amount_label = "Стоимость строки без налога"
        if amount_field is None or amount_field.status == "absent":
            amount_field = row.fact_amount
            amount_label = "Стоимость строки"

        findings.extend(
            _check_line(
                row.price,
                row.fact_qty,
                amount_field,
                line_tolerance,
                amount_label=amount_label,
                quantity_label="Фактическое количество",
                entity_id=row.id,
            )
        )

    for item in sorted(kit.work_items, key=lambda item: item.id):
        hourly = item.price.status == item.qty.status == "absent"
        if hourly:
            if item.rate is None or item.hours is None:
                continue
            price, quantity = item.rate, item.hours
        else:
            price, quantity = item.price, item.qty
        findings.extend(
            _check_line(
                price,
                quantity,
                item.amount,
                line_tolerance,
                amount_label="Стоимость строки калькуляции",
                quantity_label="Часы" if hourly else "Количество",
                entity_id=item.id,
                hourly=hourly,
            )
        )

    labor_findings = []
    for statement in kit.labor_statements:
        for row in statement.rows:
            labor_findings.extend(
                _check_line(
                    row.rate,
                    row.hours,
                    row.amount,
                    line_tolerance,
                    amount_label="Сумма строки бухгалтерской справки",
                    quantity_label="Часы",
                    hourly=True,
                )
            )
    findings.extend(sorted(labor_findings, key=_labor_finding_order))
    findings.extend(_check_document_totals(kit, total_tolerance))
    findings.extend(_check_finance_totals(kit, total_tolerance))
    findings.extend(_check_labor_chains(kit, total_tolerance))
    return findings


def _read_tolerance(raw: object, label: str) -> Decimal:
    """Читает включительный денежный допуск без преобразования через float.

    Args:
        raw: Значение из настроек проверки.
        label: Вид допуска для текста ошибки.

    Returns:
        Конечный неотрицательный допуск.

    Raises:
        ValueError: Значение нельзя использовать как денежный допуск.
    """
    if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
        raise ValueError(f"Денежный допуск {label} A01 задаётся точным десятичным числом")
    try:
        tolerance = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f'Некорректный допуск {label} A01. Пример значения "0.01".') from exc
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError(f"Денежный допуск {label} A01 должен быть конечным и неотрицательным")
    return tolerance


def _check_document_totals(kit: Kit, tolerance: Decimal) -> list[Finding]:
    """Сверяет итоги по шапкам акта и УПД в пределах их документов и страниц.

    Args:
        kit: Комплект с шапками и фактическими строками.
        tolerance: Максимальное расхождение для итогов.

    Returns:
        Замечания по сумме строк, вычету и НДС.
    """
    rows_by_doc: dict[str, list[ActRow]] = defaultdict(list)
    for row in kit.act_rows:
        rows_by_doc[row.doc_id].append(row)
    headers_by_doc: dict[str, list[DocHeader]] = defaultdict(list)
    for header in kit.headers:
        if header.kind in ("act", "upd"):
            headers_by_doc[header.doc_id].append(header)

    findings = []
    for doc_id, headers in sorted(headers_by_doc.items()):
        for header in sorted(headers, key=lambda item: item.id):
            overlaps = any(
                other is not header
                and other.page_from <= header.page_to
                and header.page_from <= other.page_to
                for other in headers
            )
            net_subtotal = _upd_net_subtotal(header, tolerance)
            if not overlaps:
                findings.extend(
                    _check_subtotal(
                        header, rows_by_doc[doc_id], tolerance, net_subtotal=net_subtotal
                    )
                )
            findings.extend(_check_deduction(header, tolerance, net_subtotal=net_subtotal))
            findings.extend(_check_vat(header, tolerance))
    return findings


def _upd_net_subtotal(header: DocHeader, tolerance: Decimal) -> bool:
    """Определяет базу итога УПД по шапке до сверки с суммами строк."""
    if not upd_without_deduction(header):
        return False
    return upd_subtotal_basis(header) == "net" or upd_net_totals(header, tolerance) is not None


def _check_subtotal(
    header: DocHeader, rows: list[ActRow], tolerance: Decimal, *, net_subtotal: bool
) -> list[Finding]:
    """Сверяет напечатанные итоги с полными колонками той же налоговой базы."""
    unique_rows: dict[str, ActRow] = {}
    for row in rows:
        if row.page_to < header.page_from or row.page_from > header.page_to:
            continue
        if row.page_from < header.page_from or row.page_to > header.page_to:
            return []
        if unique_rows.setdefault(row.id, row) != row:
            return []
    if not unique_rows:
        return []

    ordered = [row for _, row in sorted(unique_rows.items())]
    gross = [upd_gross_field(row) if header.kind == "upd" else row.fact_amount for row in ordered]
    if not net_subtotal:
        return _compare_column(
            header, header.subtotal, "Всего по документу", ordered, gross, tolerance
        )
    return [
        *_compare_column(
            header,
            header.subtotal,
            "Всего без НДС",
            ordered,
            [row.fact_amount_net for row in ordered],
            tolerance,
            net=True,
        ),
        *_compare_column(header, header.total, "Итого к оплате", ordered, gross, tolerance),
    ]


def _compare_column(
    header: DocHeader,
    printed: Sourced[Decimal],
    label: str,
    rows: list[ActRow],
    fields: list[Sourced[Decimal] | None],
    tolerance: Decimal,
    *,
    net: bool = False,
) -> list[Finding]:
    """Сверяет одну колонку, если подтверждены итог и сумма каждой строки."""
    actual = _document_value(printed, header)
    if actual is None:
        return []
    amounts = []
    sides = []
    row_label = "Стоимость строки без НДС" if net else "Стоимость строки"
    for row, field in zip(rows, fields, strict=True):
        if field is None or (amount := _document_value(field, row)) is None:
            return []
        amounts.append(amount)
        sides.append(_money_side(row_label, amount, field, row.id))
    return _compare_total(
        _money_side(label, actual, printed, header.id),
        actual,
        _sum_money(amounts),
        tolerance,
        "Сумма строк без НДС" if net else "Сумма фактических стоимостей строк",
        sides,
    )


def _check_deduction(header: DocHeader, tolerance: Decimal, *, net_subtotal: bool) -> list[Finding]:
    """Сверяет итог к оплате с итогом до вычета за минусом вычета.

    Без вычета итог к оплате может быть и суммой «всего» и НДС: так записан
    УПД, где «всего» стоит без налога. С вычетом прибавка НДС не допускается.

    Args:
        header: Шапка с итогами и возможным вычетом.
        tolerance: Максимальное расхождение для итогов.
        net_subtotal: В шапке УПД итог «всего» указан без НДС.

    Returns:
        Замечание по итогу после вычета или пустой список.
    """
    subtotal = _document_value(header.subtotal, header)
    total = _document_value(header.total, header)
    if subtotal is None or total is None:
        return []
    sources = [_money_side("Всего по документу", subtotal, header.subtotal, header.id)]
    expected = subtotal
    if net_subtotal:
        vat = _document_value(header.vat, header)
        if vat is None:
            return []
        sources.append(_money_side("НДС по документу", vat, header.vat, header.id))
        expected = _sum_money((subtotal, vat))
    if header.deduction.status != "absent":
        deduction = _document_value(header.deduction, header)
        if deduction is None or deduction < 0:
            return []
        sources.append(
            _money_side("Неподтверждённые расходы", deduction, header.deduction, header.id)
        )
        expected = _sum_money((expected, deduction.copy_negate()))
    return _compare_total(
        _money_side("Итого к оплате", total, header.total, header.id),
        total,
        expected,
        tolerance,
        "Расчётный итог к оплате",
        sources,
    )


def _check_vat(header: DocHeader, tolerance: Decimal) -> list[Finding]:
    """Сверяет НДС внутри итога по ставке или по явной записи об освобождении.

    Args:
        header: Шапка с НДС, итогом и ставкой в процентах.
        tolerance: Максимальное расхождение для итогов.

    Returns:
        Замечание по сумме НДС или пустой список.
    """
    vat = _document_value(header.vat, header)
    if vat is None:
        return []
    assert header.vat.evidence is not None
    observed = _money_side("НДС по документу", vat, header.vat, header.id)
    if header.vat_rate.status == "absent" and _vat_exempt(header.vat.evidence.quote, vat):
        return _compare_total(observed, vat, Decimal(0), tolerance, "НДС при освобождении", [])

    rate = _document_value(header.vat_rate, header)
    total = _document_value(header.total, header)
    if rate is None or rate < 0 or total is None:
        return []
    percent = Fraction(rate)
    cents = _round_kopecks(Fraction(total) * percent / (100 + percent))
    coefficient = Decimal(cents).as_tuple()
    expected = Decimal((coefficient.sign, coefficient.digits, -2))
    sources = [
        _money_side("Итого к оплате", total, header.total, header.id),
        Compared(
            label="Ставка НДС",
            value=f"{_format_number(rate)} %",
            evidence=header.vat_rate.evidence,
            entity_id=header.id,
        ),
    ]
    return _compare_total(observed, vat, expected, tolerance, "Расчётный НДС", sources)


def _vat_exempt(quote: str, vat: Decimal) -> bool:
    """Распознаёт освобождение в цитате одного поля НДС.

    Args:
        quote: Цитата подтверждённого поля НДС.
        vat: Значение НДС из этого поля.

    Returns:
        Признак явной записи об освобождении отдельно или вместе с этой суммой.
    """
    text = " ".join(quote.casefold().split()).rstrip(".")
    if text == "ндс не облагается":
        return True
    amount = r"([+-]?\d+(?:[.,]\d+)?)"
    match = re.fullmatch(rf"ндс не облагается\s*:\s*{amount}", text) or re.fullmatch(
        rf"сумма ндс\s*:?\s+{amount}[.;]\s*ндс не облагается", text
    )
    return match is not None and Decimal(match[1].replace(",", ".")) == vat


def _check_finance_totals(kit: Kit, tolerance: Decimal) -> list[Finding]:
    """Сверяет суммы факта и зачёта с соответствующими итогами ФО."""
    headers = sorted(
        (header for header in kit.headers if header.kind == "fin_report"),
        key=lambda header: header.id,
    )
    findings = []
    for header in headers:
        if any(
            other is not header
            and other.doc_id == header.doc_id
            and other.page_from <= header.page_to
            and header.page_from <= other.page_to
            for other in headers
        ):
            continue
        rows = [
            row
            for row in kit.fin_rows
            if row.doc_id == header.doc_id
            and row.page_from <= header.page_to
            and header.page_from <= row.page_to
        ]
        if (
            not rows
            or not header.currency
            or any(
                not header.page_from <= row.page_from <= row.page_to <= header.page_to
                or row.currency != header.currency
                for row in rows
            )
        ):
            continue

        columns: tuple[tuple[_FinanceColumn, Sourced[Decimal], str, str], ...] = (
            (
                "fact_amount",
                header.fact_total,
                "Итого фактических затрат",
                "Сумма фактических затрат",
            ),
            ("accepted_amount", header.total, "Итого принято к зачёту", "Сумма к зачёту"),
        )
        column_findings: dict[str, Finding] = {}
        for column, field, label, calculated_label in columns:
            observed = _document_value(field, header)
            if observed is None:
                continue
            summed = _sum_finance_column(rows, column)
            if summed is not None:
                expected, sources = summed
                differences = _compare_total(
                    _money_side(label, observed, field, header.id),
                    observed,
                    expected,
                    tolerance,
                    calculated_label,
                    sources,
                )
                for item in differences:
                    key = fingerprint(_CHECK_ID, item.compared)
                    previous = column_findings.get(key)
                    if previous is not None:
                        item = _arithmetic_finding(
                            f"{previous.message} {item.message}",
                            [*previous.compared, *item.compared],
                            recommendation="Сверьте итоги фактических затрат и сумм к зачёту.",
                        )
                    column_findings[key] = item
        findings.extend(column_findings.values())
    return findings


def _sum_finance_column(
    rows: Sequence[FinTableRow], column: _FinanceColumn
) -> tuple[Decimal, list[Compared]] | None:
    """Складывает подтверждённую колонку ФО с учётом общих ячеек.

    Общая ячейка имеет одновременно один ключ группы и одно основание
    в выбранной колонке. Отдельные ячейки других колонок считаются по строкам.

    Args:
        rows: Строки одного ФО и одной валюты.
        column: Столбец денежных значений.

    Returns:
        Сумма и основания строк или `None` при неполном чтении либо конфликте.
    """
    unique: dict[str, FinTableRow] = {}
    group_spans: dict[str, tuple[int, int]] = {}
    for row in rows:
        if unique.setdefault(row.id, row) != row:
            return None
        if row.amount_group is not None:
            first, last = group_spans.get(row.amount_group, (row.page_from, row.page_to))
            group_spans[row.amount_group] = min(first, row.page_from), max(last, row.page_to)

    cells: dict[tuple[str, str, int, tuple[int, ...]], list[tuple[Evidence, Decimal, Compared]]] = (
        defaultdict(list)
    )
    values: list[Decimal] = []
    sources = []
    for row in sorted(unique.values(), key=lambda item: item.id):
        field = row.fact_amount if column == "fact_amount" else row.accepted_amount
        value = _confirmed_value(field)
        evidence = field.evidence
        first, last = (
            (row.page_from, row.page_to)
            if row.amount_group is None
            else group_spans[row.amount_group]
        )
        if (
            value is None
            or evidence is None
            or evidence.doc_id != row.doc_id
            or not first <= evidence.page <= last
        ):
            return None
        label = (
            "Фактическая сумма строки ФО"
            if column == "fact_amount"
            else "Принято к зачёту по строке ФО"
        )
        side = _money_side(label, value, field, row.id)
        sources.append(side)
        if row.amount_group is None:
            values.append(value)
        else:
            key = row.amount_group, evidence.doc_id, evidence.page, tuple(evidence.line_ids)
            cells[key].append((evidence, value, side))

    for group in cells.values():
        # Два коротких фрагмента могут входить в общую полную цитату,
        # но не друг в друга. Порядок сторон в отчёте остаётся по ID.
        anchors: list[Evidence] = []
        for evidence, _, _ in sorted(group, key=lambda item: len(item[0].quote), reverse=True):
            if not any(_same_finance_cell(evidence, anchor) for anchor in anchors):
                anchors.append(evidence)
        counted: dict[int, Decimal] = {}
        for evidence, value, side in group:
            matches = [
                i for i, anchor in enumerate(anchors) if _same_finance_cell(evidence, anchor)
            ]
            if len(matches) != 1:
                return None
            [index] = matches
            if index in counted:
                if counted[index] != value:
                    return None
                side.label = "Та же объединённая ячейка ФО"
            else:
                counted[index] = value
                values.append(value)
    return (_sum_money(values), sources) if values else None


def _same_finance_cell(left: Evidence | None, right: Evidence | None) -> bool:
    """Сопоставляет основания одной колонки и группы финансовой таблицы.

    Вложенные цитаты обозначают одну ячейку при совпадении рамок и строк.
    Для оснований без строк требуется полное совпадение.

    Args:
        left: Первое основание.
        right: Второе основание.

    Returns:
        Признак повторного чтения одной ячейки.
    """
    if left is None or right is None:
        return False
    if left == right:
        return True
    return (
        left.doc_id == right.doc_id
        and left.page == right.page
        and bool(left.line_ids)
        and left.line_ids == right.line_ids
        and left.bbox is not None
        and left.bbox == right.bbox
        and bool(left.quote and right.quote)
        and (left.quote in right.quote or right.quote in left.quote)
    )


def _check_labor_chains(kit: Kit, tolerance: Decimal) -> list[Finding]:
    """Сверяет фактические затраты явно связанных строк с итогом справки с НДС."""
    primaries: dict[str, list[PrimaryDoc]] = defaultdict(list)
    for primary in kit.primary_docs:
        if primary.kind == "labor_statement":
            primaries[primary.id].append(primary)
    statements: dict[str, list[LaborStatement]] = defaultdict(list)
    for statement in kit.labor_statements:
        statements[statement.primary_doc_id].append(statement)
    links_by_ref: dict[str, list[Link]] = defaultdict(list)
    for link in kit.links:
        if link.kind == "docref_primary" and link not in links_by_ref[link.left_id]:
            links_by_ref[link.left_id].append(link)

    rows_by_primary: dict[str, list[FinTableRow]] = defaultdict(list)
    refs_by_primary: dict[str, list[tuple[FinTableRow, DocRef, Link]]] = defaultdict(list)
    blocked = set()
    unresolved_docs = set()
    primary_ids = set(primaries)
    for row in sorted(kit.fin_rows, key=lambda item: item.id):
        targets, pairs, unresolved = _labor_targets(row, links_by_ref, primary_ids)
        if unresolved:
            unresolved_docs.add(row.doc_id)
        if pairs is None or len(targets) > 1:
            blocked.update(targets)
        elif targets:
            [target] = targets
            rows_by_primary[target].append(row)
            refs_by_primary[target].extend((row, ref, link) for ref, link in pairs)

    findings = []
    for primary_id, rows in sorted(rows_by_primary.items()):
        if (
            primary_id in blocked
            or len(primaries[primary_id]) != 1
            or len(statements[primary_id]) != 1
        ):
            continue
        [primary] = primaries[primary_id]
        [statement] = statements[primary_id]
        doc_ids = {row.doc_id for row in rows}
        if (
            len(doc_ids) != 1
            or doc_ids & unresolved_docs
            or not primary.currency
            or any(row.currency != primary.currency for row in rows)
            or statement.doc_id != primary.doc_id
            or not primary.page_from <= statement.page_from <= statement.page_to <= primary.page_to
            or _shared_with_unlinked_row(rows, kit.fin_rows)
        ):
            continue
        observed = _document_value(statement.total_gross, statement)
        summed = _sum_finance_column(rows, "fact_amount")
        if observed is None or summed is None:
            continue
        expected, sources = summed
        links = refs_by_primary[primary_id]
        sources.extend(_labor_reference_sides(links))
        findings.extend(
            _compare_total(
                _money_side(
                    "Итог бухгалтерской справки с НДС",
                    observed,
                    statement.total_gross,
                    statement.id,
                ),
                observed,
                expected,
                tolerance,
                "Сумма связанных фактических затрат ФО",
                sources,
                confidence=min(link.score for _, _, link in links),
            )
        )
    return findings


def _labor_targets(
    row: FinTableRow, links_by_ref: dict[str, list[Link]], primary_ids: set[str]
) -> tuple[set[str], list[tuple[DocRef, Link]] | None, bool]:
    """Различает надёжные связи со справками и возможные неполные цепочки."""
    targets = set()
    pairs = []
    invalid = False
    unresolved = False
    for ref in sorted(row.doc_refs, key=lambda item: item.id):
        links = links_by_ref.get(ref.id, [])
        known = {
            link.right_id
            for link in links
            if link.right_id is not None and link.right_id in primary_ids
        }
        if ref.kind != "labor_statement" and not known:
            continue
        targets.update(known)
        if not known:
            unresolved = True
        if (
            not known
            or len(links) != 1
            or links[0].method == "partial"
            or ref.kind not in ("labor_statement", None)
            or not any(
                _ref_evidence(field, row) is not None for field in (ref.number, ref.doc_date)
            )
        ):
            invalid = True
        else:
            pairs.append((ref, links[0]))
    return targets, None if invalid else pairs, unresolved


def _shared_with_unlinked_row(rows: Sequence[FinTableRow], all_rows: Sequence[FinTableRow]) -> bool:
    """Проверяет, можно ли отнести всю объединённую ячейку к одной справке."""
    linked = {row.id for row in rows}
    for row in rows:
        if row.amount_group is not None and any(
            other.id not in linked
            and other.doc_id == row.doc_id
            and other.amount_group == row.amount_group
            and (
                _confirmed_value(other.fact_amount) is None
                or _same_finance_cell(other.fact_amount.evidence, row.fact_amount.evidence)
            )
            for other in all_rows
        ):
            return True
    return False


def _labor_reference_sides(links: Sequence[tuple[FinTableRow, DocRef, Link]]) -> list[Compared]:
    """Сохраняет подтверждённые цитаты ссылок на справку из финансовой таблицы."""
    sides = []
    for row, ref, _ in links:
        for label, field in (
            ("Номер справки в ФО", ref.number),
            ("Дата справки в ФО", ref.doc_date),
        ):
            evidence = _ref_evidence(field, row)
            if evidence is not None:
                side = Compared(
                    label=label, value=str(field.value), evidence=evidence, entity_id=ref.id
                )
                if side not in sides:
                    sides.append(side)
    return sides


def _ref_evidence[T](field: Sourced[T], row: FinTableRow) -> Evidence | None:
    """Возвращает основание подтверждённого реквизита ссылки из документа ФО."""
    evidence = field.evidence
    if (
        field.status != "grounded"
        or field.value is None
        or evidence is None
        or evidence.doc_id != row.doc_id
    ):
        return None
    return evidence


def _money_side(label: str, value: Decimal, field: Sourced[Decimal], entity_id: str) -> Compared:
    """Форматирует денежную сторону сверки.

    Args:
        label: Подпись стороны.
        value: Подтверждённая денежная сумма.
        field: Исходное поле с основанием.
        entity_id: ID сущности, которой принадлежит поле.

    Returns:
        Сторона сверки с исходным основанием и ID.
    """
    return Compared(
        label=label,
        value=_format_number(value, min_fraction_digits=2),
        evidence=field.evidence,
        entity_id=entity_id,
    )


def _compare_total(
    observed: Compared,
    actual: Decimal,
    expected: Decimal,
    tolerance: Decimal,
    expected_label: str,
    sources: list[Compared],
    *,
    confidence: float = 1.0,
) -> list[Finding]:
    """Сравнивает фактическое денежное значение и расчёт в пределах допуска.

    Args:
        observed: Первая сторона с основанием проверяемого поля.
        actual: Значение проверяемого поля.
        expected: Расчётное значение.
        tolerance: Максимальное расхождение для итогов.
        expected_label: Подпись расчётной стороны.
        sources: Исходные поля, использованные в расчёте.
        confidence: Минимальная оценка использованных связей.

    Returns:
        Замечание об итогах при превышении допуска или пустой список.
    """
    if _sum_money((actual, expected.copy_negate())).copy_abs() <= tolerance:
        return []
    expected_text = _format_number(expected, min_fraction_digits=2)
    compared = [
        observed,
        Compared(label=expected_label, value=expected_text, evidence=None),
        *sources,
    ]
    return [
        _arithmetic_finding(
            f"{observed.label} {observed.value} расходится с расчётом {expected_text}.",
            compared,
            recommendation="Сверьте значения итогов и их расчёт по документу.",
            confidence=confidence,
        )
    ]


def _check_line(
    price_field: Sourced[Decimal],
    quantity_field: Sourced[Decimal],
    amount_field: Sourced[Decimal],
    tolerance: Decimal,
    *,
    amount_label: str,
    quantity_label: str,
    entity_id: str | None = None,
    hourly: bool = False,
) -> list[Finding]:
    """Формирует замечание по трём подтверждённым полям одной строки.

    Args:
        price_field: Цена за единицу или почасовая ставка.
        quantity_field: Количество единиц или часов.
        amount_field: Стоимость из строки документа.
        tolerance: Максимальное допустимое расхождение.
        amount_label: Подпись стоимости в замечании.
        quantity_label: Подпись количества в сравнении.
        entity_id: ID исходной строки акта, УПД или калькуляции. У строки
            бухгалтерской справки собственного ID нет.
        hourly: Для почасового расчёта сверяется только произведение.

    Returns:
        Одно замечание с исходными основаниями или пустой список.
    """
    price = _confirmed_value(price_field)
    quantity = _confirmed_value(quantity_field)
    amount = _confirmed_value(amount_field)
    if price is None or quantity is None or amount is None:
        return []

    expected = _check_product(price, quantity, amount, tolerance, allow_rounded_price=not hourly)
    if expected is None:
        return []

    amount_text, expected_text, price_text = (
        _format_number(value, min_fraction_digits=2) for value in (amount, expected, price)
    )
    compared = [
        Compared(
            label=amount_label,
            value=amount_text,
            evidence=amount_field.evidence,
            entity_id=entity_id,
        ),
        Compared(label="Расчётная стоимость", value=expected_text, evidence=None),
        Compared(
            label="Ставка" if hourly else "Цена",
            value=price_text,
            evidence=price_field.evidence,
            entity_id=entity_id,
        ),
        Compared(
            label=quantity_label,
            value=_format_number(quantity),
            evidence=quantity_field.evidence,
            entity_id=entity_id,
        ),
    ]
    return [
        _arithmetic_finding(
            f"{amount_label} {amount_text} расходится с расчётом {expected_text}.", compared
        )
    ]


def _arithmetic_finding(
    message: str, compared: list[Compared], *, recommendation: str = "", confidence: float = 1.0
) -> Finding:
    """Создаёт замечание A01 и направляет основание VLM без строк в ручную проверку.

    Args:
        message: Текст расхождения.
        compared: Стороны сравнения с основаниями.
        recommendation: Особая рекомендация для этого расхождения.
        confidence: Уверенность до применения коэффициента канала реестром.

    Returns:
        Замечание для передачи реестру.
    """
    image_only = any(
        side.evidence is not None and side.evidence.channel == "vlm" and not side.evidence.line_ids
        for side in compared
    )
    return Finding(
        check_id=_CHECK_ID,
        message=message,
        recommendation=recommendation,
        confidence=confidence,
        compared=compared,
        bucket="manual" if image_only else None,
    )


def _labor_finding_order(finding: Finding) -> tuple[str, int, tuple[int, ...], float, float, str]:
    """Упорядочивает замечания по исходному месту строки справки.

    Args:
        finding: Замечание с подтверждённой суммой строки на первой стороне.

    Returns:
        Документ, страница, строки, положение рамки и содержимое замечания
        для устойчивого порядка при совпадении места.
    """
    evidence = finding.compared[0].evidence
    assert evidence is not None
    bbox = evidence.bbox
    return (
        evidence.doc_id,
        evidence.page,
        tuple(evidence.line_ids),
        bbox.y0 if bbox is not None else 0.0,
        bbox.x0 if bbox is not None else 0.0,
        finding.model_dump_json(),
    )


def _confirmed_value(field: Sourced[Decimal]) -> Decimal | None:
    """Возвращает число только для поля с подтверждённым основанием.

    Args:
        field: Извлечённая сумма, цена или количество.

    Returns:
        Подтверждённое число, включая ноль, или `None`.
    """
    if field.status != "grounded" or field.evidence is None:
        return None
    return field.value


def _format_number(value: Decimal, *, min_fraction_digits: int = 0) -> str:
    """Приводит численно равные значения к одной записи без округления.

    Args:
        value: Значение для текста и стороны сравнения.
        min_fraction_digits: Минимальное число дробных разрядов.

    Returns:
        Число с десятичной запятой и без лишних дробных нулей.
    """
    number = value.copy_abs() if value.is_zero() else value
    whole, _, fraction = format(number, "f").partition(".")
    fraction = fraction.rstrip("0").ljust(min_fraction_digits, "0")
    return f"{whole},{fraction}" if fraction else whole


def _check_product(
    price: Decimal,
    quantity: Decimal,
    amount: Decimal,
    tolerance: Decimal,
    *,
    allow_rounded_price: bool = True,
) -> Decimal | None:
    """Проверяет произведение с учётом того, что цена могла быть округлена.

    Нулевое количество допускает только сравнение с произведением.

    Args:
        price: Цена за единицу или ставка.
        quantity: Фактическое количество или число часов.
        amount: Стоимость из документа.
        tolerance: Максимальное допустимое абсолютное расхождение.
        allow_rounded_price: Разрешить обратную сверку округлённой цены.

    Returns:
        Расчётная стоимость при расхождении или `None`, если строка согласована.
    """
    product_digits = len(price.as_tuple().digits) + len(quantity.as_tuple().digits)
    product_high = price.adjusted() + quantity.adjusted() + 1
    product_low = product_high + 1 - product_digits
    amount_low = amount.adjusted() + 1 - len(amount.as_tuple().digits)
    highest_place = max(product_high, amount.adjusted())
    lowest_place = min(product_low, amount_low)
    # Вмещаем все разряды обоих чисел и возможный перенос при вычитании.
    with localcontext(prec=highest_place - lowest_place + 2):
        expected = price * quantity
        if (amount - expected).copy_abs() <= tolerance:
            return None

    if (
        allow_rounded_price
        and quantity != 0
        and Fraction(price) == _round_unit_price(amount, quantity)
    ):
        return None
    return expected


def _round_unit_price(amount: Decimal, quantity: Decimal) -> Fraction:
    """Округляет точное частное стоимости и количества до копеек.

    Деление выполняется в точных дробях. При половине копейки результат
    предварительно округляется от нуля по правилу `ROUND_HALF_UP`.

    Args:
        amount: Стоимость из документа.
        quantity: Ненулевое фактическое количество.

    Returns:
        Округлённая цена за единицу как точная дробь.
    """
    return _round_kopecks(Fraction(amount) / Fraction(quantity)) * Fraction(_KOPECK)
