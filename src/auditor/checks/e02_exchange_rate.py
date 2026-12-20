"""Проверяет наличие документа с курсом при подтверждённых валютных расходах."""

import re

from auditor.checks import check
from auditor.checks.a01_arithmetic import _money_side
from auditor.checks.primary_data import (
    confirmed,
    incomplete_primary,
    missing_side,
    primary_area,
    primary_side,
    protect_vlm,
)
from auditor.config import RuleParams
from auditor.models import Compared, Finding, Kit

_ID = "E02_exchange_rate"
_CODE = re.compile(r"[A-Z]{3}")


@check(id=_ID, type="E", needs=["fin_rows"], optional=["primary_docs"])
def exchange_rate_document(kit: Kit, params: RuleParams) -> list[Finding]:
    """Ищет подтверждение курса в первичке без сверки даты и пересчёта.

    На весь комплект достаточно одной записи об отсутствии документа.
    Для каждой валюты в ней сохраняется подтверждённый пример расхода.
    """
    contract = params.get("currency", "RUB")
    if not isinstance(contract, str) or _CODE.fullmatch(contract) is None:
        raise ValueError(f"{_ID}: currency задаётся трёхбуквенным кодом, например RUB")
    rates = [doc for doc in kit.primary_docs if doc.kind == "fx_rate"]
    if any(primary_side(doc) is not None for doc in rates):
        return []
    sides: dict[str, Compared] = {}
    for row in sorted(kit.fin_rows, key=lambda row: (row.doc_id, row.page_from, row.id)):
        code = row.currency.strip().upper()
        if code in {contract, "XXX"} or _CODE.fullmatch(code) is None or code in sides:
            continue
        field = confirmed(row.fact_amount, row)
        if field is None or field.value is None or not field.value.is_finite() or field.value <= 0:
            continue
        sides[code] = _money_side(f"Фактический расход в {code}", field.value, field, row.id)
    if not sides:
        return []
    area = primary_area(kit)
    manual = bool(rates) or incomplete_primary(kit)
    message = (
        f"Для валютных расходов документ с курсом пересчёта не найден. Область поиска: {area}."
    )
    if manual:
        message += " Первичка прочитана не полностью."
    return [
        protect_vlm(
            Finding(
                check_id=_ID,
                compared=[*sides.values(), missing_side(area)],
                message=message,
                confidence=1,
                bucket="manual" if manual else None,
            )
        )
    ]
