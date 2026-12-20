"""B02: заявленные количество и стоимость по строке согласованы между актом, СО и ФО.

Правила из пояснения к B02 в разделе 6 архитектуры:

- Строка акта или УПД и строка финансовой таблицы сводятся через общую строку
  калькуляции (связи `calc_act` и `calc_fin`). Сводные строки пропускаются:
  их разбирает B03.
- Фактическое количество строки акта сверяется со столбцом фактического
  количества ФО (`qty_fact`). Если такого столбца в таблице нет (старая форма),
  то с количеством в графе «Калькуляция» (`qty_plan`): там стоит объём за период.
- Фактическая стоимость строки акта в обеих формах сверяется с `plan_amount`.
  Строке УПД достаточно совпадения стоимости с налогом или без него. Столбец
  фактических затрат (`fact_amount`) в сверку не входит: затраты исполнителя
  законно меньше стоимости услуги.
- Количество из текста СО берётся у раздела, связанного со строкой калькуляции
  (`section_workitem`), и сверяется с количеством ФО, а без ФО с количеством
  акта. Если заявленных количеств у разделов несколько, берётся то, предмет
  которого начинается как слово из наименования строки. Если такое не одно,
  СО не сверяется.
- На каждое расходящееся значение выдаётся отдельная запись. Сколько работ
  подтверждено скриншотами, система не считает.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from auditor.checks.registry import check
from auditor.checks.row_links import (
    PLACE,
    RowLinks,
    document_kinds,
    evidence_of,
    grounded,
    inferred_upd_gross,
    money_text,
    quantity_text,
    row_links,
    tolerance,
    upd_gross_field,
    upd_net_field,
    within_tolerance,
)
from auditor.config import RuleParams
from auditor.models import (
    ActRow,
    Claim,
    Compared,
    Evidence,
    Finding,
    FinTableRow,
    Kit,
    Sourced,
    WorkItem,
)

_CHECK_ID = "B02_rows"
_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{4,}")
_STEM = 5
"""Сколько первых букв предмета из СО должно совпасть с началом слова наименования."""


@dataclass(frozen=True)
class _Value:
    """Одна сторона сверки: значение, его запись и место в документе.

    `alternatives` хранит другие допустимые записи той же суммы у строки УПД:
    стоимость без налога и расчётную сумму с НДС по итогам документа.
    """

    value: Decimal
    text: str
    place: str
    label: str
    evidence: Evidence
    entity_id: str
    alternatives: tuple[Decimal, ...] = ()


@check(
    id=_CHECK_ID,
    type="B",
    needs=["work_items", "links"],
    optional=["act_rows", "fin_rows", "sections"],
)
def declared_values(kit: Kit, params: RuleParams) -> list[Finding]:
    """Сверяет количество и стоимость строки между актом или УПД, СО и ФО.

    Args:
        kit: Комплект со строками калькуляции и связями.
        params: `tolerance` задаёт денежный допуск, по умолчанию 0,01.

    Returns:
        По записи на каждое расходящееся значение.
    """
    limit = tolerance(params, "tolerance", _CHECK_ID)
    kinds = document_kinds(kit)
    inferred = inferred_upd_gross(kit, kinds, limit)
    acts, fins = row_links(kit, "calc_act"), row_links(kit, "calc_fin")
    act_rows = {row.id: row for row in kit.act_rows}
    fin_rows = {row.id: row for row in kit.fin_rows}
    fact_columns = {row.doc_id for row in kit.fin_rows if row.qty_fact.status != "absent"}
    findings: list[Finding] = []
    for item in kit.work_items:
        paired_acts = _paired(acts, item, act_rows)
        paired_fins = _paired(fins, item, fin_rows)
        fin, fin_score = paired_fins[0] if len(paired_fins) == 1 else (None, 1.0)
        fin_qty = _fin_quantity(fin, fact_columns) if fin is not None else None
        title = _item_title(item)
        for act, act_score in paired_acts:
            if fin is None:
                continue
            place = PLACE["upd" if kinds.get(act.doc_id) == "upd" else "act"]
            scores = (act_score, fin_score)
            act_qty = _value(act.fact_qty, act, place, f"Количество {place}", quantity_text)
            findings += _compare("Количество", title, act_qty, fin_qty, Decimal(0), scores)
            fin_amount = _value(
                fin.plan_amount, fin, PLACE["fin_report"], "Плановая стоимость в ФО", money_text
            )
            upd = kinds.get(act.doc_id) == "upd"
            act_amount = _act_amount(
                act, place, upd=upd, inferred=inferred.get(act.id), reject_gross=act.id in inferred
            )
            findings += _compare("Стоимость", title, act_amount, fin_amount, limit, scores)
        claimed = _claim(kit, item, [grounded(act.name) for act, _ in paired_acts])
        if claimed is None:
            continue
        claim, claim_score, section_id = claimed
        claim_value = _claim_value(claim, section_id)
        if fin_qty is not None:
            scores = (claim_score, fin_score)
            findings += _compare("Количество", title, claim_value, fin_qty, Decimal(0), scores)
        elif len(paired_acts) == 1:
            act, act_score = paired_acts[0]
            place = PLACE["upd" if kinds.get(act.doc_id) == "upd" else "act"]
            act_qty = _value(act.fact_qty, act, place, f"Количество {place}", quantity_text)
            scores = (claim_score, act_score)
            findings += _compare("Количество", title, claim_value, act_qty, Decimal(0), scores)
    return findings


def _paired[R: ActRow | FinTableRow](
    links: RowLinks, item: WorkItem, rows: dict[str, R]
) -> list[tuple[R, float]]:
    """Находит строки документа, у которых эта строка калькуляции единственная пара.

    Args:
        links: Связи строк документа с калькуляцией.
        item: Строка калькуляции.
        rows: Строки документа по идентификатору.

    Returns:
        Строки с оценкой связи; сводные строки не входят.
    """
    return [
        (rows[row_id], score)
        for row_id, score in links.rows_of.get(item.id, {}).items()
        if row_id in rows and links.single_item(row_id) is not None
    ]


def _value(
    sourced: Sourced[Decimal] | None,
    row: ActRow | FinTableRow,
    place: str,
    label: str,
    write: Callable[[Decimal], str],
) -> _Value | None:
    """Готовит сторону сверки из подтверждённого значения строки.

    Args:
        sourced: Значение строки; `None`, если такой графы у строки нет.
        row: Строка, которой оно принадлежит.
        place: Где стоит значение: «в акте».
        label: Подпись стороны без номера строки.
        write: Функция записи значения: количество или сумма.

    Returns:
        Сторона сверки или `None`, если значение не подтверждено цитатой.
    """
    value, evidence = grounded(sourced), evidence_of(sourced)
    if value is None or evidence is None:
        return None
    number = grounded(row.number)
    full_label = f"{label}, строка {number}" if number else label
    return _Value(value, write(value), place, full_label, evidence, row.id)


def _act_amount(
    act: ActRow, place: str, *, upd: bool, inferred: Decimal | None, reject_gross: bool
) -> _Value | None:
    """Готовит стоимость строки и допустимые суммы другой налоговой базы УПД."""
    gross = upd_gross_field(act) if upd else act.fact_amount
    if upd and reject_gross:
        gross = None
    side = _value(gross, act, place, f"Стоимость {place}", money_text)
    net_field = upd_net_field(act) if upd else None
    net = _value(net_field, act, place, f"Стоимость без налога {place}", money_text)
    side = side or net
    if side is None:
        return None
    alternatives = tuple(
        dict.fromkeys(
            value
            for value in (net.value if net else None, inferred)
            if value is not None and value != side.value
        )
    )
    return _Value(
        side.value, side.text, side.place, side.label, side.evidence, side.entity_id, alternatives
    )


def _fin_quantity(row: FinTableRow, fact_columns: set[str]) -> _Value | None:
    """Готовит количество строки ФО: фактическое, а в старой форме из графы «Калькуляция».

    Args:
        row: Строка финансовой таблицы.
        fact_columns: Документы ФО, в таблице которых есть столбец фактического количества.

    Returns:
        Сторона сверки или `None`, если количество не подтверждено.
    """
    place = PLACE["fin_report"]
    if row.doc_id in fact_columns:
        return _value(row.qty_fact, row, place, "Фактическое количество в ФО", quantity_text)
    label = "Количество в графе «Калькуляция» ФО"
    return _value(row.qty_plan, row, place, label, quantity_text)


def _claim(
    kit: Kit, item: WorkItem, names: Sequence[str | None]
) -> tuple[Claim, float, str] | None:
    """Выбирает заявленное в СО количество для строки калькуляции.

    Args:
        kit: Комплект.
        item: Строка калькуляции.
        names: Наименования связанных строк акта, чтобы выбрать из нескольких количеств.

    Returns:
        Заявленное количество, оценка связи раздела и раздел; `None`, если выбрать нельзя.
    """
    sections = {section.id: section for section in kit.sections}
    claims: list[tuple[Claim, float, str]] = []
    for link in kit.links:
        ends = (link.left_id, link.right_id)
        if link.kind != "section_workitem" or item.id not in ends:
            continue
        section_id = next((end for end in ends if end in sections), None)
        if section_id is None:
            continue
        claims += [
            (claim, link.score, section_id)
            for claim in sections[section_id].claims
            if grounded(claim.quantity) is not None
        ]
    if len(claims) > 1:
        words = _words([grounded(item.name), *names])
        claims = [pair for pair in claims if _subject_matches(pair[0].subject, words)]
    return claims[0] if len(claims) == 1 else None


def _claim_value(claim: Claim, section_id: str) -> _Value | None:
    """Готовит сторону сверки из заявленного в СО количества раздела `section_id`."""
    value, evidence = grounded(claim.quantity), evidence_of(claim.quantity)
    if value is None or evidence is None:
        return None
    text = f"{quantity_text(value)} {claim.subject}".strip()
    place = PLACE["content_report"]
    return _Value(value, text, place, "Заявлено в СО", evidence, section_id)


def _words(names: Sequence[str | None]) -> set[str]:
    """Собирает слова наименований в нижнем регистре."""
    return {word.casefold() for name in names if name for word in _WORD.findall(name)}


def _subject_matches(subject: str, words: set[str]) -> bool:
    """Проверяет, что предмет количества из СО назван в наименовании строки.

    Args:
        subject: Предмет из СО: «рассылок».
        words: Слова наименований строки калькуляции и акта.

    Returns:
        Истина, если какое-то слово наименования начинается с первых букв слова предмета.
    """
    stems = {word.casefold()[:_STEM] for word in _WORD.findall(subject)}
    return any(word.startswith(stem) for stem in stems for word in words)


def _item_title(item: WorkItem) -> str:
    """Называет строку калькуляции для текста замечания: «по пункту 3 калькуляции»."""
    number, name = grounded(item.number), grounded(item.name)
    if number:
        return f"по пункту {number} калькуляции"
    if name:
        return f"по строке «{name}»"
    return "по строке калькуляции"


def _compare(
    what: str,
    title: str,
    left: _Value | None,
    right: _Value | None,
    limit: Decimal,
    scores: Sequence[float],
) -> list[Finding]:
    """Сверяет две стороны и выдаёт запись, если значения расходятся.

    Args:
        what: «Количество» или «Стоимость».
        title: Строка калькуляции для текста: «по пункту 3 калькуляции».
        left: Первая сторона; `None`, если значения нет.
        right: Вторая сторона; `None`, если значения нет.
        limit: Допуск; для количества 0.
        scores: Оценки использованных связей.

    Returns:
        Одна запись или пустой список.
    """
    if left is None or right is None:
        return []
    candidates = [left.value, *left.alternatives]
    if any(within_tolerance(value, right.value, limit) for value in candidates):
        return []
    message = f"{what} {title} расходится: {left.place} {left.text}, {right.place} {right.text}."
    compared = [
        Compared(
            label=side.label, value=side.text, evidence=side.evidence, entity_id=side.entity_id
        )
        for side in (left, right)
    ]
    return [Finding(check_id=_CHECK_ID, message=message, confidence=min(scores), compared=compared)]
