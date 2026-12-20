"""Проверяет календарные окна зарплатных платежей, налогов и взносов."""

import re
from calendar import monthrange
from datetime import date

from auditor.checks import check
from auditor.checks.period_data import (
    confirmed,
    confirmed_period,
    purpose_month,
    range_text,
    reporting_period,
)
from auditor.config import RuleParams
from auditor.models import Compared, DateRange, Finding, Kit

_ID = "C02_payment_windows"
_PAYROLL = re.compile(
    r"\b(?:зарплат\w*|заработн\w+\s+плат\w+|оплат\w+\s+труд\w*|з\s*/\s*п)\b",
    re.IGNORECASE,
)
_PAYMENT_LABELS = {
    "advance": "Аванс по зарплате",
    "salary": "Расчёт по зарплате",
    "tax": "Налог",
    "contributions": "Взносы",
}


@check(id=_ID, type="C", needs=["period", "primary_docs"])
def payment_windows(kit: Kit, params: RuleParams) -> list[Finding]:
    """Проверяет дату платежа для одного отчётного месяца.

    Список задаёт настройка правила (`bucket` в rules.yaml), а не код.
    Подтверждённый период или явный месяц в назначении сверяет C01.
    Для остальных платежей используем окно. Вид advance без прямого
    указания на зарплату может означать аванс поставщику.
    """
    report = reporting_period(kit)
    if report is None:
        return []
    period, reference = report
    if (period.start.year, period.start.month) != (period.end.year, period.end.month):
        return []
    windows = _windows(period.start, params)
    findings = []
    for payment in sorted(kit.primary_docs, key=lambda payment: payment.id):
        kind = payment.payment_kind
        if payment.kind != "payment_order" or kind is None or kind not in windows:
            continue
        issued = confirmed(payment.doc_date, payment)
        purpose = confirmed(payment.purpose, payment)
        if (
            issued is None
            or purpose is None
            or (kind == "advance" and not _PAYROLL.search(purpose[0]))
        ):
            continue
        if any(confirmed_period(field, payment) for field in payment.periods):
            continue
        if purpose_month(payment, period) is not None:
            continue
        day, evidence = issued
        window = windows[kind]
        if window.start <= day <= window.end:
            continue
        findings.append(
            Finding(
                check_id=_ID,
                message=f"Дата платежа «{_PAYMENT_LABELS[kind]}» вне окна {range_text(window)}.",
                compared=[
                    Compared(
                        label="Дата платёжного поручения",
                        value=f"{day:%d.%m.%Y}",
                        evidence=evidence,
                        entity_id=payment.id,
                    ),
                    reference,
                ],
                confidence=1,
            )
        )
    return findings


def _day(params: RuleParams, key: str, default: int) -> int:
    """Читает включительную границу окна из конфигурации."""
    day = params.get(key, default)
    if not isinstance(day, int) or isinstance(day, bool) or not 1 <= day <= 31:
        raise ValueError(f"{_ID}: {key} должен быть целым числом от 1 до 31")
    return day


def _windows(month: date, params: RuleParams) -> dict[str, DateRange]:
    """Строит окна М и М+1 с учётом длины месяца и перехода года."""
    year, number = month.year, month.month
    advance = _day(params, "advance_start_day", 16)
    salary = _day(params, "salary_end_day", 15)
    fiscal = _day(params, "tax_contributions_end_day", 28)
    last_day = monthrange(year, number)[1]
    windows = {}
    if advance <= last_day:
        windows["advance"] = DateRange(
            start=date(year, number, advance), end=date(year, number, last_day)
        )
    year, number = year + (number == 12), number % 12 + 1
    if year <= date.max.year:
        first = date(year, number, 1)
        last_day = monthrange(year, number)[1]
        for kind, limit in (("salary", salary), ("tax", fiscal), ("contributions", fiscal)):
            windows[kind] = DateRange(start=first, end=date(year, number, min(last_day, limit)))
    return windows
