"""B03: строки акта, УПД и финансовой таблицы повторяют калькуляцию.

Правила из раздела 6 архитектуры (B03 и пояснения к нему):

- Состав строк. Строка документа без пары в калькуляции даёт запись «вручную». Строка
  калькуляции без пары в документе замечания не даёт: акт за месяц не обязан
  повторять все строки калькуляции. Сводная строка, связанная с несколькими
  строками калькуляции, даёт одну запись на документ, остальные сверки по ней
  не выполняются.
- У строки с одной парой сверяются наименование (жёсткие токены: латинские
  буквы-коды и числа) и единица измерения.
- На равенство с калькуляцией количество и сумма сверяются в графе
  «предусмотрено договором» акта и в строках УПД. Сумма строки УПД совпала,
  если с калькуляцией совпала стоимость с налогом или без него.
- В фактических графах акта и в финансовой таблице стоят объёмы за период,
  поэтому там сверяется цена единицы: сумма, делённая на количество. В ФО цена
  берётся из плановой графы: столбец фактических затрат в сверку не входит.
- Если плановая графа документа (план акта, строки УПД, план ФО) расходится
  с калькуляцией по нескольким строкам (`many_rows`, по умолчанию 2), выдаётся
  одна запись в список «вручную» вместо записей по строкам: запись предлагает
  проверить, не изменена ли калькуляция дополнительным соглашением и в той ли
  редакции составлен документ. Текст верен и с допсоглашением в комплекте, и без
  него.
- Если ни одна строка документа не сопоставлена с калькуляцией (сводная строка
  вместо позиций), выдаётся одна запись «вручную» о составе строк на документ и по записи
  на строку, чья единица не встречается в калькуляции.
- Если фактические суммы ФО даны не в валюте договора (`currency`, по умолчанию
  RUB), выдаётся одно замечание о валюте на документ.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from auditor.checks.registry import check
from auditor.checks.row_links import (
    OF_DOCUMENT,
    RowLinks,
    document_kinds,
    evidence_of,
    grounded,
    inferred_upd_gross,
    money_text,
    price_differs,
    quantity_text,
    row_links,
    same_hard_tokens,
    same_unit,
    tolerance,
    unit_keys,
    unit_price,
    upd_gross_field,
    upd_net_field,
    within_tolerance,
)
from auditor.config import RuleParams
from auditor.models import (
    ActRow,
    Compared,
    Evidence,
    Finding,
    FinTableRow,
    Kit,
    Sourced,
    WorkItem,
)

_CHECK_ID = "B03_calculation"
_ROW_NORM = {"act": "act_rows_match_calc"}
"""Норма для состава, наименований, единиц и плана строк: у акта есть своя."""

_COMPOSITION_NORM = {"act": "act_rows_match_calc", "fin_report": "ft_order_matches_calc"}
"""Норма для строки без пары и сводной строки."""

_LABEL = {"act": "Акт", "upd": "УПД", "fin_report": "ФО"}
_CURRENCY_ALIASES = {"rur": "rub", "руб": "rub", "рубль": "rub", "рублей": "rub", "₽": "rub"}

type _DocKind = Literal["act", "upd", "fin_report"]
type _Row = ActRow | FinTableRow


@dataclass(frozen=True)
class _Mismatch:
    """Расхождение одной строки с калькуляцией.

    `plan` отмечает плановую графу: такие расхождения по нескольким строкам
    сводятся в одну запись «вручную».
    """

    row_id: str
    row_number: str
    detail: str
    sides: tuple[Compared, Compared]
    score: float
    norm_key: str | None
    plan: bool


@dataclass(frozen=True)
class _Settings:
    """Параметры правила после разбора."""

    limit: Decimal
    many_rows: int
    currency: str
    units: dict[str, str]


@check(id=_CHECK_ID, type="B", needs=["work_items"], optional=["act_rows", "fin_rows", "links"])
def calculation(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет строки акта, УПД и финансовой таблицы с калькуляцией.

    Args:
        kit: Комплект со строками калькуляции и связями.
        params: `tolerance` (денежный допуск, 0,01), `many_rows` (со скольких строк
            расхождение плановой графы идёт одной записью «вручную», 2),
            `currency` (валюта договора, RUB), `unit_synonyms` (группы равнозначных
            записей единиц).

    Returns:
        Записи о составе строк, наименованиях, единицах, количествах, суммах и валюте.

    Raises:
        ValueError: Параметр задан неверно.
    """
    settings = _settings(params)
    kinds = document_kinds(kit)
    inferred = inferred_upd_gross(kit, kinds, settings.limit)
    items = {item.id: item for item in kit.work_items}
    findings: list[Finding] = []
    for link_kind, rows in (("calc_act", kit.act_rows), ("calc_fin", kit.fin_rows)):
        links = row_links(kit, link_kind)
        by_document: dict[str, list[_Row]] = {}
        for row in rows:
            by_document.setdefault(row.doc_id, []).append(row)
        for doc_id, doc_rows in by_document.items():
            kind: _DocKind = (
                "fin_report"
                if link_kind == "calc_fin"
                else ("upd" if kinds.get(doc_id) == "upd" else "act")
            )
            findings += _document(kind, doc_rows, links, items, settings, inferred)
    findings += _currency(kit, settings.currency)
    return findings


def _settings(params: RuleParams) -> _Settings:
    """Разбирает параметры правила.

    Args:
        params: Параметры из настроек.

    Returns:
        Допуск, порог числа строк, валюта договора и словарь единиц.

    Raises:
        ValueError: Порог строк не целое число не меньше 2 или синонимы не списки строк.
    """
    many_rows = params.get("many_rows", 2)
    if isinstance(many_rows, bool) or not isinstance(many_rows, int) or many_rows < 2:
        raise ValueError("Параметр many_rows в B03 задаётся целым числом не меньше 2")
    synonyms = params.get("unit_synonyms", [])
    if not isinstance(synonyms, list) or not all(
        isinstance(group, list) and all(isinstance(unit, str) for unit in group)
        for group in synonyms
    ):
        raise ValueError("Параметр unit_synonyms в B03 задаётся списком списков строк")
    return _Settings(
        limit=tolerance(params, "tolerance", _CHECK_ID),
        many_rows=many_rows,
        currency=str(params.get("currency", "RUB")),
        units=unit_keys(synonyms),
    )


def _document(
    kind: _DocKind,
    rows: Sequence[_Row],
    links: RowLinks,
    items: dict[str, WorkItem],
    settings: _Settings,
    inferred: dict[str, Decimal | None],
) -> list[Finding]:
    """Сверяет строки одного документа с калькуляцией.

    Args:
        kind: Вид документа.
        rows: Строки документа по порядку.
        links: Связи строк этого вида с калькуляцией.
        items: Строки калькуляции по идентификатору.
        settings: Параметры правила.
        inferred: Восстановленные суммы с НДС по ID строк УПД.

    Returns:
        Записи по документу.
    """
    findings: list[Finding] = []
    if items and not any(links.items_of.get(row.id) for row in rows):
        return _unpaired_document(kind, rows, items, settings)
    summaries: list[tuple[_Row, list[tuple[WorkItem, float]]]] = []
    mismatches: list[_Mismatch] = []
    for row in rows:
        linked = links.items_of.get(row.id, {})
        if len(linked) > 1:
            summaries.append((row, [(items[item_id], score) for item_id, score in linked.items()]))
        elif linked:
            [(item_id, score)] = linked.items()
            mismatches += _compare_row(
                kind,
                row,
                items[item_id],
                score,
                settings,
                inferred.get(row.id),
                reject_gross=row.id in inferred,
            )
        elif links.active and (finding := _unpaired(kind, row)) is not None:
            findings.append(finding)
    if summaries:
        findings += _summary(kind, summaries)
    plan = [mismatch for mismatch in mismatches if mismatch.plan]
    if len({mismatch.row_id for mismatch in plan}) >= settings.many_rows:
        findings.append(_plan_record(kind, plan))
        mismatches = [mismatch for mismatch in mismatches if not mismatch.plan]
    findings += [_finding(kind, mismatch) for mismatch in mismatches]
    return findings


def _compare_row(
    kind: _DocKind,
    row: _Row,
    item: WorkItem,
    score: float,
    settings: _Settings,
    inferred: Decimal | None = None,
    *,
    reject_gross: bool = False,
) -> list[_Mismatch]:
    """Сверяет строку документа с её парой в калькуляции.

    Args:
        kind: Вид документа.
        row: Строка документа.
        item: Строка калькуляции.
        score: Оценка связи.
        settings: Параметры правила.
        inferred: Расчётная сумма с НДС для сверки или `None`.
        reject_gross: Исключить исходную графу с НДС.

    Returns:
        Расхождения строки.
    """
    pair = _Pair(kind, row, item, score)
    found = [
        pair.text("наименование", row.name, item.name, same_hard_tokens),
        pair.text("единица", row.unit, item.unit, lambda a, b: same_unit(a, b, settings.units)),
    ]
    if isinstance(row, ActRow) and kind == "act":
        found += [
            pair.number("количество по договору", row.plan_qty, item.qty, Decimal(0)),
            pair.number("стоимость по договору", row.plan_amount, item.amount, settings.limit),
            pair.price(row.fact_amount, row.fact_qty, item.price, settings.limit, plan=False),
        ]
    elif isinstance(row, ActRow):
        found += [
            pair.number("количество", row.fact_qty, item.qty, Decimal(0)),
            pair.upd_amount(row, item, settings.limit, inferred, reject_gross=reject_gross),
        ]
    elif isinstance(row, FinTableRow):
        found.append(pair.price(row.plan_amount, row.qty_plan, item.price, settings.limit))
    return [mismatch for mismatch in found if mismatch is not None]


@dataclass(frozen=True)
class _Pair:
    """Строка документа и её пара в калькуляции: готовит расхождения по графам."""

    kind: _DocKind
    row: _Row
    item: WorkItem
    score: float

    def text(
        self,
        what: str,
        row_value: Sourced[str],
        item_value: Sourced[str],
        same: Callable[[str, str], bool | None],
    ) -> _Mismatch | None:
        """Сверяет текстовую графу: наименование или единицу.

        Args:
            what: Название графы для текста.
            row_value: Значение в документе.
            item_value: Значение в калькуляции.
            same: Сравнение; `None` означает «сравнить нельзя».

        Returns:
            Расхождение или `None`.
        """
        left, right = grounded(row_value), grounded(item_value)
        if left is None or right is None or same(left, right) is not False:
            return None
        detail = f"{what} «{left}», в калькуляции «{right}»"
        return self._mismatch(what, f"«{left}»", f"«{right}»", row_value, item_value, detail)

    def number(
        self,
        what: str,
        row_value: Sourced[Decimal],
        item_value: Sourced[Decimal],
        limit: Decimal,
    ) -> _Mismatch | None:
        """Сверяет графу на равенство с калькуляцией.

        Args:
            what: Название графы для текста.
            row_value: Значение в документе.
            item_value: Значение в калькуляции.
            limit: Допуск: 0 для количества, денежный для суммы.

        Returns:
            Расхождение или `None`.
        """
        left, right = grounded(row_value), grounded(item_value)
        if left is None or right is None or abs(left - right) <= limit:
            return None
        write = quantity_text if limit == 0 else money_text
        detail = f"{what} {write(left)}, в калькуляции {write(right)}"
        return self._mismatch(
            what, write(left), write(right), row_value, item_value, detail, plan=True
        )

    def upd_amount(
        self,
        row: ActRow,
        item: WorkItem,
        limit: Decimal,
        inferred: Decimal | None = None,
        *,
        reject_gross: bool = False,
    ) -> _Mismatch | None:
        """Сверяет стоимость строки УПД: совпасть может стоимость с налогом или без него.

        При замене ненадёжного брутто сохраняется исходная цитата нетто.

        Args:
            row: Строка УПД.
            item: Строка калькуляции.
            limit: Денежный допуск.
            inferred: Расчётная сумма с НДС для сверки или `None`.
            reject_gross: Исключить исходную графу с НДС.

        Returns:
            Расхождение или `None`.
        """
        expected = grounded(item.amount)
        gross = None if reject_gross else upd_gross_field(row)
        values = [
            (value, sourced)
            for sourced in (gross, upd_net_field(row))
            if sourced is not None and (value := grounded(sourced)) is not None
        ]
        if expected is None or not values:
            return None
        candidates = [value for value, _ in values]
        if inferred is not None:
            candidates.append(inferred)
        if any(within_tolerance(value, expected, limit) for value in candidates):
            return None
        value, sourced = values[0]
        detail = f"стоимость {money_text(value)}, в калькуляции {money_text(expected)}"
        return self._mismatch(
            "стоимость",
            money_text(value),
            money_text(expected),
            sourced,
            item.amount,
            detail,
            plan=True,
        )

    def price(
        self,
        amount: Sourced[Decimal],
        qty: Sourced[Decimal],
        price: Sourced[Decimal],
        limit: Decimal,
        *,
        plan: bool = True,
    ) -> _Mismatch | None:
        """Сверяет цену единицы: сумма строки, делённая на количество.

        Args:
            amount: Сумма строки.
            qty: Количество строки.
            price: Цена единицы в калькуляции.
            limit: Денежный допуск.
            plan: Графа плановая.

        Returns:
            Расхождение или `None`.
        """
        values = [grounded(amount), grounded(qty), grounded(price)]
        if any(value is None for value in values):
            return None
        total, count, expected = (value for value in values if value is not None)
        computed = unit_price(total, count)
        if computed is None or not price_differs(total, count, expected, limit):
            return None
        written = f"{money_text(computed)} ({money_text(total)} / {quantity_text(count)})"
        detail = f"цена единицы {written}, в калькуляции {money_text(expected)}"
        return self._mismatch(
            "цена единицы", written, money_text(expected), amount, price, detail, plan=plan
        )

    def _mismatch(
        self,
        what: str,
        row_text: str,
        item_text: str,
        row_value: Sourced[str] | Sourced[Decimal],
        item_value: Sourced[str] | Sourced[Decimal],
        detail: str,
        *,
        plan: bool = False,
    ) -> _Mismatch:
        """Собирает расхождение с двумя сторонами: документ и калькуляция."""
        number = _row_number(self.row)
        item_number = grounded(self.item.number)
        item_label = f"Калькуляция, строка {item_number}" if item_number else "Калькуляция"
        sides = (
            Compared(
                label=f"{_LABEL[self.kind]}, строка {number}: {what}",
                value=row_text,
                evidence=evidence_of(row_value),
                entity_id=self.row.id,
            ),
            Compared(
                label=f"{item_label}: {what}",
                value=item_text,
                evidence=evidence_of(item_value),
                entity_id=self.item.id,
            ),
        )
        # Цена единицы в фактической графе и в ФО нормой о составе акта не покрыта.
        norm_key = None if what == "цена единицы" else _ROW_NORM.get(self.kind)
        return _Mismatch(self.row.id, number, detail, sides, self.score, norm_key, plan)


def _finding(kind: _DocKind, mismatch: _Mismatch) -> Finding:
    """Превращает расхождение строки в замечание."""
    return Finding(
        check_id=_CHECK_ID,
        message=(
            f"Строка {mismatch.row_number} {OF_DOCUMENT[kind]} не повторяет калькуляцию: "
            f"{mismatch.detail}."
        ),
        confidence=mismatch.score,
        compared=list(mismatch.sides),
        norm_key=mismatch.norm_key,
    )


def _plan_record(kind: _DocKind, plan: Sequence[_Mismatch]) -> Finding:
    """Сводит расхождения плановой графы по нескольким строкам в одну запись «вручную».

    Args:
        kind: Вид документа.
        plan: Расхождения плановой графы.

    Returns:
        Запись в список «вручную» со сторонами всех расхождений.
    """
    numbers = list(dict.fromkeys(mismatch.row_number for mismatch in plan))
    return Finding(
        check_id=_CHECK_ID,
        message=(
            f"Плановые значения {OF_DOCUMENT[kind]} расходятся с калькуляцией "
            f"по {len(numbers)} строкам ({', '.join(numbers)}): проверьте, не изменена ли "
            "калькуляция дополнительным соглашением и в той ли редакции составлен документ."
        ),
        confidence=min(mismatch.score for mismatch in plan),
        compared=[side for mismatch in plan for side in mismatch.sides],
        norm_key=_ROW_NORM.get(kind),
        bucket="manual",
    )


def _unpaired(kind: _DocKind, row: _Row) -> Finding | None:
    """Выдаёт замечание о строке документа без пары в калькуляции.

    Args:
        kind: Вид документа.
        row: Строка без пары.

    Returns:
        Замечание или `None`, если у строки нет основания.
    """
    evidence = _row_evidence(row)
    if evidence is None:
        return None
    number, name = _row_number(row), grounded(row.name)
    named = f" «{name}»" if name else ""
    return Finding(
        check_id=_CHECK_ID,
        message=f"Строки {number}{named} {OF_DOCUMENT[kind]} нет в калькуляции.",
        confidence=1.0,
        # На выданных пакетах такие записи дают только ошибки чтения таблиц: ни одной
        # эталонной находки и две записи на принятом пакете (калибровка 8.6).
        bucket="manual",
        compared=[
            Compared(
                label=f"{_LABEL[kind]}, строка {number}",
                value=name or number,
                evidence=evidence,
                entity_id=row.id,
            ),
            Compared(label="Калькуляция", value="пары нет", evidence=None),
        ],
        norm_key=_COMPOSITION_NORM.get(kind),
    )


def _unpaired_document(
    kind: _DocKind, rows: Sequence[_Row], items: dict[str, WorkItem], settings: _Settings
) -> list[Finding]:
    """Выдаёт записи о документе, ни одна строка которого не сопоставлена с калькуляцией.

    Так выглядит одна сводная строка вместо позиций калькуляции. Одна запись
    о составе строк на документ идёт в список «вручную»: сводная строка бывает
    и в принятых пакетах. Единица с цифрами или совпавшая со словом единицы
    калькуляции записи не даёт: так выглядят ошибки чтения таблиц. По строке,
    чья единица не встречается в калькуляции, отдельная запись о единице.
    Остальные графы без пары сверить не с чем.

    Args:
        kind: Вид документа.
        rows: Строки документа.
        items: Строки калькуляции по идентификатору.
        settings: Параметры правила.

    Returns:
        Записи о составе строк и о единицах; пусто, если у строк нет основания.
    """
    found = next((found for row in rows if (found := _row_evidence(row))), None)
    if found is None:
        return []
    # Запись о документе целиком: без номеров строк и без строки калькуляции в основании,
    # иначе отпечаток зависит от того, какие строки модель назвала в этом прогоне.
    evidence = found.model_copy(update={"line_ids": []})
    findings = [
        Finding(
            check_id=_CHECK_ID,
            message=(
                f"Ни одна из {len(rows)} строк {OF_DOCUMENT[kind]} не сопоставлена "
                f"с {len(items)} позициями калькуляции: проверьте состав строк."
            ),
            confidence=1.0,
            # Сводная строка бывает и в принятых пакетах (помесячная калькуляция),
            # а строки ФО со своей нумерацией сопоставление связывает не всегда.
            bucket="manual",
            compared=[
                Compared(
                    label=f"{_LABEL[kind]}, строк",
                    value=str(len(rows)),
                    evidence=evidence,
                    entity_id=f"{kind}:{rows[0].doc_id}",
                ),
                Compared(label="Калькуляция, позиций", value=str(len(items)), evidence=None),
            ],
            norm_key=_COMPOSITION_NORM.get(kind),
        )
    ]
    units = [(unit, item) for item in items.values() if (unit := grounded(item.unit))]
    for row in rows:
        unit, unit_evidence = grounded(row.unit), evidence_of(row.unit)
        if unit is None or unit_evidence is None or not units:
            continue
        if any(char.isdigit() for char in unit) or any(
            same_unit(unit, other, settings.units)
            or any(same_unit(unit, word, settings.units) for word in other.split())
            for other, _ in units
        ):
            continue
        findings.append(
            Finding(
                check_id=_CHECK_ID,
                message=(
                    f"Единица «{unit}» строки {_row_number(row)} {OF_DOCUMENT[kind]} "
                    "не встречается в калькуляции."
                ),
                confidence=1.0,
                compared=[
                    Compared(
                        label=f"{_LABEL[kind]}, единица",
                        value=unit,
                        evidence=unit_evidence,
                        entity_id=row.id,
                    ),
                    Compared(
                        label="Единицы калькуляции",
                        value=", ".join(dict.fromkeys(other for other, _ in units)),
                        evidence=evidence_of(units[0][1].unit),
                        entity_id=units[0][1].id,
                    ),
                ],
            )
        )
    return findings


def _summary(
    kind: _DocKind, summaries: Sequence[tuple[_Row, list[tuple[WorkItem, float]]]]
) -> list[Finding]:
    """Выдаёт одну запись на документ о сводных строках.

    Args:
        kind: Вид документа.
        summaries: Сводные строки со связанными строками калькуляции.

    Returns:
        Одна запись или пустой список, если у сводных строк нет оснований.
    """
    compared: list[Compared] = []
    parts: list[str] = []
    scores: list[float] = []
    for row, linked in summaries:
        evidence = _row_evidence(row)
        if evidence is None:
            continue
        number = _row_number(row)
        item_numbers = [grounded(item.number) or "?" for item, _ in linked]
        parts.append(
            f"строка {number} стоит вместо {len(linked)} строк калькуляции "
            f"({', '.join(item_numbers)})"
        )
        compared.append(
            Compared(
                label=f"{_LABEL[kind]}, сводная строка {number}",
                value=grounded(row.name) or number,
                evidence=evidence,
                entity_id=row.id,
            )
        )
        compared += [
            Compared(
                label=f"Калькуляция, строка {grounded(item.number) or '?'}",
                value=grounded(item.name),
                evidence=evidence_of(item.name),
                entity_id=item.id,
            )
            for item, _ in linked
        ]
        scores += [score for _, score in linked]
    if not parts:
        return []
    return [
        Finding(
            check_id=_CHECK_ID,
            message=f"Сводные строки {OF_DOCUMENT[kind]}: {'; '.join(parts)}.",
            confidence=min(scores),
            compared=compared,
            norm_key=_COMPOSITION_NORM.get(kind),
        )
    ]


def _currency(kit: Kit, currency: str) -> list[Finding]:
    """Выдаёт одно замечание на финансовый отчёт, факт которого не в валюте договора.

    Args:
        kit: Комплект.
        currency: Валюта договора.

    Returns:
        Замечания о валюте.
    """
    expected = _currency_key(currency)
    findings: list[Finding] = []
    seen: set[str] = set()
    for row in kit.fin_rows:
        if row.doc_id in seen or _currency_key(row.currency) == expected:
            continue
        evidence = next(
            (
                found
                for found in (evidence_of(row.fact_amount), evidence_of(row.accepted_amount))
                if found is not None
            ),
            row.evidence,
        )
        if evidence is None:
            continue
        seen.add(row.doc_id)
        findings.append(
            Finding(
                check_id=_CHECK_ID,
                message=(
                    f"Фактические суммы финансового отчёта указаны в валюте {row.currency}, "
                    f"а калькуляция договора в {currency}."
                ),
                confidence=1.0,
                compared=[
                    Compared(
                        label="Валюта фактических сумм ФО",
                        value=row.currency,
                        evidence=evidence,
                        entity_id=row.id,
                    ),
                    # Валюта договора задана настройкой `currency`, а не цитатой. Основание
                    # из первой подтверждённой суммы калькуляции менялось бы от прогона
                    # к прогону вместе с отпечатком записи.
                    Compared(label="Валюта договора", value=currency, evidence=None),
                ],
            )
        )
    return findings


def _currency_key(currency: str) -> str:
    """Приводит запись валюты к ключу: RUB, «руб.» и «₽» дают один ключ."""
    key = currency.strip().rstrip(".").casefold()
    return _CURRENCY_ALIASES.get(key, key)


def _row_number(row: _Row) -> str:
    """Номер строки документа для текста; «?», если номер не подтверждён."""
    return grounded(row.number) or "?"


def _row_evidence(row: _Row) -> Evidence | None:
    """Основание строки: наименование, номер или строка таблицы целиком."""
    return evidence_of(row.name) or evidence_of(row.number) or row.evidence
