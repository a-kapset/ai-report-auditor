"""Сверяет фактические затраты финансовой таблицы с полной суммой первички."""

from collections import defaultdict
from decimal import Decimal
from typing import get_args

from auditor.checks import check
from auditor.checks.a01_arithmetic import (
    _format_number,
    _money_side,
    _same_finance_cell,
    _sum_money,
)
from auditor.checks.primary_data import confirmed, primary_targets, protect_vlm, same_requisites
from auditor.checks.row_links import tolerance
from auditor.config import RuleParams
from auditor.models import (
    Compared,
    Finding,
    FinTableRow,
    Kit,
    Link,
    PrimaryDoc,
    PrimaryKind,
    Sourced,
)

_ID = "B06_primary_amounts"
_EXCLUDED = {"invoice", "offer", "labor_statement"}
_PAYROLL = {"salary", "advance", "tax", "contributions"}


@check(id=_ID, type="B", needs=["fin_rows", "primary_docs", "links"])
def primary_amounts(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет факт с суммой однозначно связанных приложений одной валюты.

    Счёт может покрывать другой период. Бухгалтерскую справку сверяет A01.
    Если документы разных видов могут подтверждать один и тот же расход,
    их суммы не складываются без основания независимости.
    """
    limit = tolerance(params, "tolerance", _ID)
    kinds = _kinds(params)
    links = primary_targets(kit)
    docs = {doc.id: doc for doc in kit.primary_docs}
    usage: dict[str, set[str]] = defaultdict(set)
    for row in kit.fin_rows:
        for ref in row.doc_refs:
            for doc_id in links.get(ref.id, {}):
                usage[doc_id].add(row.id)
    result = []
    for rows in _fact_groups(kit.fin_rows):
        target = _target(rows, kinds, links, docs)
        if not target:
            continue
        row_ids = {row.id for row in rows}
        if any(usage[doc_id] - row_ids for doc_id in target):
            continue
        if finding := _compare(rows, target, docs, limit):
            result.append(protect_vlm(finding))
    return result


def _kinds(params: RuleParams) -> set[str]:
    """Читает точные виды приложений из конфигурации B06."""
    value = params.get("primary_kinds", ["vat_invoice", "act"])
    if not isinstance(value, list) or not all(
        isinstance(kind, str) and kind in get_args(PrimaryKind) for kind in value
    ):
        raise ValueError(f"{_ID}: primary_kinds должен быть списком видов первичных документов")
    return set(value) - _EXCLUDED


def _fact_groups(rows: list[FinTableRow]) -> list[list[FinTableRow]]:
    """Собирает строки одной физической ячейки факта по основаниям.

    Маркер amount_group бывает общим только для зачёта. Раздельные
    подтверждённые ячейки факта тогда остаются разными суммами.
    """
    named: dict[tuple[str, str], list[FinTableRow]] = defaultdict(list)
    independent: list[list[FinTableRow]] = []
    for row in sorted(rows, key=lambda row: (row.doc_id, row.page_from, row.id)):
        if row.amount_group is None:
            independent.append([row])
        else:
            named[row.doc_id, row.amount_group].append(row)
    for items in named.values():
        if any(_money(row.fact_amount, row) is None for row in items):
            continue
        cells: list[list[FinTableRow]] = []
        for row in items:
            overlapping = [
                group
                for group in cells
                if any(
                    _same_finance_cell(other.fact_amount.evidence, row.fact_amount.evidence)
                    for other in group
                )
            ]
            if not overlapping:
                cells.append([row])
            else:
                # Если одна запись подтверждает, что две предыдущие относятся к
                # той же ячейке, учитываем её как один источник.
                cells = [group for group in cells if group not in overlapping]
                cells.append([*(other for group in overlapping for other in group), row])
        independent.extend(cells)
    return independent


def _money(field: Sourced[Decimal], owner: FinTableRow | PrimaryDoc) -> Decimal | None:
    """Берёт конечную подтверждённую сумму только из своего документа."""
    source = confirmed(field, owner)
    value = source.value if source is not None else None
    return value if value is not None and value.is_finite() else None


def _target(
    rows: list[FinTableRow],
    kinds: set[str],
    links: dict[str, dict[str, Link]],
    docs: dict[str, PrimaryDoc],
) -> dict[str, float] | None:
    """Не включает неполные или неоднозначные денежные цепочки."""
    target: dict[str, float] = {}
    for row in rows:
        if not any(ref.kind in kinds for ref in row.doc_refs):
            return None
        for ref in row.doc_refs:
            if ref.kind in {None, "labor_statement"}:
                return None
            if ref.kind not in kinds:
                continue
            candidates = links.get(ref.id, {})
            if len(candidates) != 1:
                return None
            [(doc_id, link)] = candidates.items()
            doc = docs[doc_id]
            if doc.kind == "payment_order" and doc.payment_kind in _PAYROLL:
                return None
            if link.method != "number" or not same_requisites(ref, row, doc):
                return None
            target[doc_id] = min(target.get(doc_id, 1.0), link.score)
    return target


def _compare(
    rows: list[FinTableRow], target: dict[str, float], docs: dict[str, PrimaryDoc], limit: Decimal
) -> Finding | None:
    """Сравнивает Decimal с включительным допуском и сохраняет основания слагаемых."""
    first = rows[0]
    currency = first.currency.strip().upper()
    fact = _money(first.fact_amount, first)
    if (
        fact is None
        or not currency
        or any(
            row.currency.strip().upper() != currency or _money(row.fact_amount, row) != fact
            for row in rows[1:]
        )
    ):
        return None
    amounts: list[Decimal] = []
    sides: list[Compared] = [
        _money_side("Фактические затраты ФО", fact, first.fact_amount, first.id)
    ]
    for doc_id in sorted(target):
        doc = docs[doc_id]
        amount = _money(doc.amount, doc)
        if amount is None or doc.currency.strip().upper() != currency:
            return None
        amounts.append(amount)
        sides.append(_money_side("Сумма первичного документа", amount, doc.amount, doc.id))
    types = {docs[doc_id].kind for doc_id in target}
    if len(types) > 1:
        # Даже если оба документа покрывают один расход, факт ниже каждого
        # из них. Не считаем дважды и не предполагаем их независимость.
        if (
            types != {"act", "vat_invoice"}
            or len(amounts) != 2
            or amounts[0] != amounts[1]
            or amounts[0] <= 0
            or _sum_money((amounts[0], fact.copy_negate())) <= limit
        ):
            return None
        shown = _format_number(amounts[0], min_fraction_digits=2)
        message = f"Фактические затраты ФО ниже суммы в акте и счёте-фактуре ({shown} {currency})."
    else:
        total = _sum_money(amounts)
        if _sum_money((fact, total.copy_negate())).copy_abs() <= limit:
            return None
        shown = _format_number(total, min_fraction_digits=2)
        message = f"Фактические затраты ФО отличаются от суммы первички {shown} {currency}."
    return Finding(
        check_id=_ID,
        message=message,
        compared=sides,
        confidence=min(target.values()),
    )
