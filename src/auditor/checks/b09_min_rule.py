"""B09: правило меньшей суммы.

Правила из раздела 6 архитектуры (B09 и пояснение к нему):

- По строке финансовой таблицы к зачёту принимается меньшая из сумм
  калькуляции (`plan_amount`) и факта (`fact_amount`). Если в строке есть
  «принято к зачёту», оно сверяется с меньшей суммой.
- Итог акта или УПД после вычета (`total`) равен сумме меньших по всем
  строкам. Эта часть работает и в старой форме, где столбца «принято к
  зачёту» нет.
- Сверка с итогом идёт, только если таблица прочитана целиком: у всех строк
  подтверждены план и факт в валюте договора, а сумма фактов строк равна
  итогу фактических затрат таблицы (`fact_total`).
- Если НДС в итогах таблицы стоит отдельной строкой (`vat` больше нуля),
  проверка пропускается целиком: факт строк дан без налога и с планом не
  сопоставим. Для пропуска достаточно прочитанного значения без подтверждённой
  цитаты: ошибиться в сторону пропуска безопаснее, чем дать ложную запись на
  принятом пакете. «НДС не облагается» (`vat` равен нулю) проверку не отключает.
  Строки без шапки финансового отчёта не сверяются: без неё не узнать, стоит
  ли в итогах таблицы НДС.
- Строки с общей суммой (`amount_group`) построчно не сверяются, а при
  наличии такой группы сверка с итогом пропускается.
- Сверка с итогом идёт, только если в комплекте одна финансовая таблица и
  один документ с итогом к оплате: акт или УПД. Как в B01, при нескольких
  кандидатах неизвестно, какой итог с какой таблицей сверять.
- Строка с фактом в другой валюте или со значением без подтверждённой
  цитаты пропускается.
"""

from dataclasses import dataclass
from decimal import Decimal

from auditor.checks.registry import check
from auditor.checks.row_links import evidence_of, grounded, money_text, tolerance
from auditor.config import RuleParams
from auditor.models import Compared, DocHeader, Finding, FinTableRow, Kit, Sourced

_CHECK_ID = "B09_min_rule"
_ROW_NORM = "ft_col_11_min"
_TOTAL_NORM = "act_sum_equals_accepted"
_TOTAL_LABEL = {"act": "Итог акта", "upd": "Итог УПД"}
_CURRENCY_ALIASES = {"rur": "rub", "руб": "rub", "рубль": "rub", "рублей": "rub", "₽": "rub"}


@dataclass(frozen=True)
class _Lesser:
    """Подтверждённые план и факт строки и меньшая из этих сумм.

    `source` называет графу меньшей суммы («калькуляция» или «факт»),
    `sourced` хранит её значение с основанием. При равных суммах берётся
    калькуляция.
    """

    plan: Decimal
    fact: Decimal
    value: Decimal
    source: str
    sourced: Sourced[Decimal]
    number: str
    row_id: str


@check(id=_CHECK_ID, type="B", needs=["fin_rows"], optional=["act", "upd", "fin_report"])
def min_rule(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет суммы к зачёту и итог акта или УПД с правилом меньшей суммы.

    Args:
        kit: Комплект со строками финансовой таблицы и шапками документов.
        params: `tolerance` (денежный допуск, 0,01), `currency` (валюта
            договора, RUB).

    Returns:
        Замечания по строкам, где к зачёту принята не меньшая сумма, и
        замечание по итогу акта или УПД, если он не равен сумме меньших.

    Raises:
        ValueError: Допуск задан неверно.
    """
    limit = tolerance(params, "tolerance", _CHECK_ID)
    currency = _currency_key(str(params.get("currency", "RUB")))
    by_document: dict[str, list[FinTableRow]] = {}
    for row in kit.fin_rows:
        by_document.setdefault(row.doc_id, []).append(row)
    findings: list[Finding] = []
    complete: list[tuple[list[_Lesser], DocHeader]] = []
    for doc_id, rows in by_document.items():
        fin_header = _fin_header(kit, doc_id)
        if fin_header is None or _vat_row(fin_header):
            continue
        lessers = {row.id: lesser for row in rows if (lesser := _lesser(row, currency))}
        findings += [
            finding
            for row in rows
            if row.amount_group is None
            and row.id in lessers
            and (finding := _row_finding(row, lessers[row.id], limit))
        ]
        if _complete(rows, lessers, fin_header, limit):
            complete.append(([lessers[row.id] for row in rows], fin_header))
    if len(by_document) == 1 and len(complete) == 1:
        [(table, fin_header)] = complete
        found = _total_finding(kit, table, fin_header, currency, limit)
        if found is not None:
            findings.append(found)
    return findings


def _fin_header(kit: Kit, doc_id: str) -> DocHeader | None:
    """Шапка финансового отчёта, к которому относятся строки; `None`, если её нет."""
    return next(
        (item for item in kit.headers if item.kind == "fin_report" and item.doc_id == doc_id),
        None,
    )


def _vat_row(header: DocHeader) -> bool:
    """В итогах таблицы НДС стоит отдельной строкой: прочитанный НДС больше нуля.

    Цитата не требуется: значение, которое не удалось подтвердить, тоже
    отключает проверку.
    """
    vat = header.vat.value
    return vat is not None and vat > 0


def _lesser(row: FinTableRow, currency: str) -> _Lesser | None:
    """Меньшая из сумм калькуляции и факта строки.

    Args:
        row: Строка финансовой таблицы.
        currency: Ключ валюты договора.

    Returns:
        Меньшая сумма или `None`, если план или факт не подтверждены цитатой
        либо факт дан в другой валюте.
    """
    plan, fact = grounded(row.plan_amount), grounded(row.fact_amount)
    if plan is None or fact is None or _currency_key(row.currency) != currency:
        return None
    if fact < plan:
        return _Lesser(plan, fact, fact, "факт", row.fact_amount, _number(row), row.id)
    return _Lesser(plan, fact, plan, "калькуляция", row.plan_amount, _number(row), row.id)


def _row_finding(row: FinTableRow, lesser: _Lesser, limit: Decimal) -> Finding | None:
    """Замечание по строке, где к зачёту принята не меньшая сумма.

    Args:
        row: Строка финансовой таблицы без общей суммы.
        lesser: Меньшая сумма строки.
        limit: Денежный допуск.

    Returns:
        Замечание или `None`, если «принято к зачёту» нет, оно не подтверждено
        или совпадает с меньшей суммой.
    """
    accepted = grounded(row.accepted_amount)
    if accepted is None or abs(accepted - lesser.value) <= limit:
        return None
    number = lesser.number
    return Finding(
        check_id=_CHECK_ID,
        message=(
            f"В строке {number} финансовой таблицы к зачёту принято {money_text(accepted)}, "
            f"а к зачёту идёт меньшая из сумм калькуляции ({money_text(lesser.plan)}) и факта "
            f"({money_text(lesser.fact)}): {money_text(lesser.value)}."
        ),
        confidence=1.0,
        compared=[
            Compared(
                label=f"ФО, строка {number}: принято к зачёту",
                value=money_text(accepted),
                evidence=evidence_of(row.accepted_amount),
                entity_id=row.id,
            ),
            Compared(
                label=f"ФО, строка {number}: {lesser.source}",
                value=money_text(lesser.value),
                evidence=evidence_of(lesser.sourced),
                entity_id=row.id,
            ),
        ],
        norm_key=_ROW_NORM,
    )


def _complete(
    rows: list[FinTableRow],
    lessers: dict[str, _Lesser],
    header: DocHeader,
    limit: Decimal,
) -> bool:
    """Проверяет, что таблица прочитана целиком и годится для сверки с итогом.

    Args:
        rows: Строки таблицы одного документа.
        lessers: Меньшие суммы строк, у которых подтверждены план и факт.
        header: Шапка финансового отчёта.
        limit: Денежный допуск.

    Returns:
        `True`, если общих сумм нет, у всех строк есть меньшая сумма и сумма
        фактов строк равна подтверждённому итогу фактических затрат.
    """
    if any(row.amount_group is not None for row in rows) or len(lessers) != len(rows):
        return False
    table_total = grounded(header.fact_total)
    if table_total is None:
        return False
    facts = sum((lesser.fact for lesser in lessers.values()), Decimal(0))
    return abs(facts - table_total) <= limit


def _total_finding(
    kit: Kit, table: list[_Lesser], fin_header: DocHeader, currency: str, limit: Decimal
) -> Finding | None:
    """Замечание по итогу акта или УПД, который не равен сумме меньших.

    Вторая сторона замечания показывает вычисленную сумму меньших и цитаты
    не имеет: такого числа в документах нет. За ней идут меньшие суммы строк
    с их цитатами, чтобы было видно, из чего сумма сложилась.

    Args:
        kit: Комплект.
        table: Меньшие суммы всех строк таблицы по порядку.
        fin_header: Шапка финансового отчёта.
        currency: Ключ валюты договора.
        limit: Денежный допуск.

    Returns:
        Замечание или `None`, если документ с итогом не единственный, итог не
        подтверждён, дан в другой валюте или равен сумме меньших.
    """
    candidates = [item for item in kit.headers if item.kind in _TOTAL_LABEL]
    if len(candidates) != 1:
        return None
    [header] = candidates
    total = grounded(header.total)
    if total is None or _currency_key(header.currency) != currency:
        return None
    expected = sum((lesser.value for lesser in table), Decimal(0))
    if abs(total - expected) <= limit:
        return None
    label = _TOTAL_LABEL[header.kind]
    return Finding(
        check_id=_CHECK_ID,
        message=(
            f"{label} {money_text(total)} не равен сумме меньших из сумм калькуляции и факта "
            f"по строкам финансовой таблицы: {money_text(expected)}."
        ),
        confidence=1.0,
        compared=[
            Compared(
                label=label,
                value=money_text(total),
                evidence=evidence_of(header.total),
                entity_id=header.id,
            ),
            Compared(
                label="Сумма меньших по строкам ФО (вычислена)",
                value=money_text(expected),
                evidence=None,
                entity_id=fin_header.id,
            ),
            *(
                Compared(
                    label=f"ФО, строка {lesser.number}: {lesser.source}",
                    value=money_text(lesser.value),
                    evidence=evidence_of(lesser.sourced),
                    entity_id=lesser.row_id,
                )
                for lesser in table
            ),
        ],
        norm_key=_TOTAL_NORM,
    )


def _number(row: FinTableRow) -> str:
    """Номер строки таблицы для текста; «?», если номер не подтверждён."""
    return grounded(row.number) or "?"


def _currency_key(currency: str) -> str:
    """Приводит запись валюты к ключу: RUB, «руб.» и «₽» дают один ключ."""
    key = currency.strip().rstrip(".").casefold()
    return _CURRENCY_ALIASES.get(key, key)
