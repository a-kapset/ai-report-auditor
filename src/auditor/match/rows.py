"""Связывает строки акта, УПД и финансовой таблицы с калькуляцией."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from functools import cache
from typing import TYPE_CHECKING, Literal

from rapidfuzz.fuzz import ratio

from auditor.match._fields import canonical_number, grounded_value
from auditor.match._fin_ordinal import fin_number_roles, point_number
from auditor.match._model_choice import PendingChoice, select_by_model
from auditor.match._subset import find_subset
from auditor.match._upd_summary import calculation_scope, single_upd_rows
from auditor.models import ActRow, FinTableRow, Kit, Link, WorkItem

if TYPE_CHECKING:
    from pymorphy3 import MorphAnalyzer

type _Row = WorkItem | ActRow | FinTableRow
type _Key = tuple[str | None, tuple[str, ...]]
type _LinkKind = Literal["calc_act", "calc_fin"]

_NUMBER = r"\d+(?:[.,:/–-]\d+)*"
# Код сохраняем целиком, чтобы сортировка не отделила буквы от их номера.
_CODE = rf"(?:[a-z]+-?{_NUMBER}|{_NUMBER}[a-z])[a-z\d]*"
_HARD_TOKENS = re.compile(rf"\b{_CODE}\b|[+−-]?{_NUMBER}%?|\b[a-z]\b")
_WORDS = re.compile(r"\w+")
_SUMMARY_NAME = re.compile(r"^\s*комплекс\s+(?:работ|услуг)\b(?:\s+по\s+(.+))?")
_PLANNED_NAME = re.compile(r"^\s*(?:оказание услуг|выполнение работ)\b")
_POINT = r"(?:[0-9]{1,6}\.)*[0-9]{1,6}"
_POINT_RANGE = rf"(?P<first>{_POINT})\s*[-–—]\s*(?P<last>{_POINT})"
_RANGE_NUMBER = re.compile(_POINT_RANGE)
_RANGE_ROW = re.compile(rf"^\s*(?P<ordinal>{_POINT}\.?)\s+{_POINT_RANGE}(?=\s|$)")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_PROJECT_INTRO = {
    "по",
    "для",
    "в",
    "на",
    "и",
    "организация",
    "подготовка",
    "проведение",
    "обеспечение",
    "участие",
}
_EVENT_TYPES = {"выставка", "форум", "конференция", "фестиваль", "ярмарка", "семинар", "конгресс"}
_UPD_GROSS = re.compile(r"\bс\s+(?:уч[её]том\s+)?(?:ндс|налогом)\b", re.IGNORECASE)
_SUMMARY_MAX_STATES = 4096
"""Ограничивает расход памяти при поиске состава сводной строки."""


def link_rows(kit: Kit, *, lexical_threshold: float) -> list[Link]:
    """Строит связи от позиции калькуляции к строкам отчётных документов.

    Подтверждённый номер только с одной стороны исключает пару.
    Сходства названий недостаточно, чтобы подтвердить номер второй строки.
    При отсутствии номера с обеих сторон допустим
    лексический поиск по подтверждённым наименованиям. В обоих случаях
    буквы-коды и числовые токены названий должны совпадать. Если таблица
    ФО нумерует собственные строки, номер не является ссылкой на пункт
    калькуляции. Такие строки проходят только лексический выбор.
    Для акта и явных ссылок ФО сравниваем номера пунктов без одной
    конечной точки. Номера в самом комплекте сохраняем для проверок.

    Args:
        kit: Комплект с извлечёнными строками.
        lexical_threshold: Включительный порог сходства от 0 до 100.

    Returns:
        Связи в порядке строк акта, УПД и финансовой таблицы.
        Для лексической связи нужен ровно один кандидат, прошедший порог.
    """
    by_key: dict[_Key, list[tuple[str, str]]] = defaultdict(list)
    ordinal, references = fin_number_roles(kit)
    by_point: dict[_Key, list[tuple[str, str]]] = defaultdict(list)
    by_tokens: dict[tuple[str, ...], list[tuple[str, str]]] = defaultdict(list)
    for item in kit.work_items:
        key, name = _describe(item)
        by_key[key].append((item.id, name))
        if references or kit.act_rows:
            by_point[(point_number(key[0]), key[1])].append((item.id, name))
        if ordinal:
            by_tokens[key[1]].append((item.id, name))

    summary_rows = single_upd_rows(kit)
    groups: tuple[tuple[_LinkKind, Sequence[ActRow | FinTableRow]], ...] = (
        ("calc_act", kit.act_rows),
        ("calc_fin", kit.fin_rows),
    )
    links = []
    pending = []
    for kind, rows in groups:
        for row in rows:
            key, name = _describe(row)
            is_ordinal = kind == "calc_fin" and row.id in ordinal
            if is_ordinal:
                candidates = by_tokens.get(key[1])
            elif (kind == "calc_fin" and row.id in references) or (
                isinstance(row, ActRow) and _in_act(kit, row)
            ):
                candidates = by_point.get((point_number(key[0]), key[1]))
            else:
                candidates = by_key.get(key)
            if row.id not in summary_rows:
                planned = _link_planned_summary(
                    kit, row, name, kind, candidates or (), lexical_threshold
                )
                if planned is not None:
                    links.extend(planned)
                    continue
            if isinstance(row, ActRow) and row.id in summary_rows:
                summary = _link_summary(kit, row, name, candidates or (), lexical_threshold)
                if summary is not None:
                    links.extend(summary)
                    continue
            if not candidates:
                continue
            if not is_ordinal and key[0] is not None and len(candidates) == 1:
                links.append(
                    Link(
                        kind=kind,
                        left_id=candidates[0][0],
                        right_id=row.id,
                        method="number",
                        score=1,
                    )
                )
                continue

            best = _pick_by_name(name, candidates, lexical_threshold)
            if best is not None:
                item_id, score = best
                links.append(
                    Link(kind=kind, left_id=item_id, right_id=row.id, method="lexical", score=score)
                )
            elif choice := _model_candidates(name, candidates):
                pending.append(PendingChoice(kind, row.id, name, choice))
    return [*links, *select_by_model(pending)]


def _in_act(kit: Kit, row: ActRow) -> bool:
    """Отличает строку акта от УПД, в том числе в многочастном файле."""
    kinds = {
        segment.kind
        for segment in kit.segments
        if segment.doc_id == row.doc_id
        and segment.kind in {"act", "upd"}
        and segment.page_from <= row.page_from <= row.page_to <= segment.page_to
    }
    return kinds == {"act"}


def _model_candidates(name: str, candidates: list[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Оставляет только набор различимых подтверждённых названий."""
    if not name or len(candidates) < 2:
        return ()
    names = {_lemmatize(title) for _, title in candidates}
    if "" in names or len(names) != len(candidates):
        return ()
    if len({item_id for item_id, _ in candidates}) != len(candidates):
        return ()
    return tuple(sorted(candidates))


def _link_summary(
    kit: Kit,
    row: ActRow,
    name: str,
    ordinary_candidates: Sequence[tuple[str, str]],
    lexical_threshold: float,
) -> list[Link] | None:
    """Связывает явный комплекс услуг из УПД с подтверждённой калькуляцией.

    Уточнение после «по» может задать общую тему позиций. Привязка ко всей
    калькуляции допустима при подтверждённом общем названии проекта с годом.
    Собственный номер строки УПД обозначает весь комплекс и не приравнивается
    к номеру отдельной позиции.

    Args:
        kit: Комплект с одной калькуляцией, для которой проверяется база НДС.
        row: Единственная строка УПД с явным указанием комплекса.
        name: Подтверждённое наименование комплекса в нижнем регистре.
        ordinary_candidates: Позиции, допустимые для обычной связи.
        lexical_threshold: Включительный порог для защиты обычной связи.

    Returns:
        Связи с единственным составом по стоимости с НДС. Пустой список
        означает, что комплект работ установлен, но состав не доказан.
        None сохраняет обычный каскад при отсутствии признаков комплекса.
    """
    summary_name = _SUMMARY_NAME.match(name)
    if summary_name is None:
        return None
    if ordinary_candidates:
        lemmas = _lemmatize(name)
        if any(
            ratio(lemmas, _lemmatize(candidate)) >= lexical_threshold
            for _, candidate in ordinary_candidates
        ):
            return None

    items = [(item, (grounded_value(item.name, item) or "").lower()) for item in kit.work_items]
    named_scope = summary_name.group(1) or ""
    scope = {word for word in _lemmatize(named_scope).split() if word.isalpha() and len(word) > 2}
    named = [
        (item, title)
        for item, title in items
        if len(scope) >= 2 and scope <= set(_lemmatize(title).split())
    ]
    named_group = len(named) >= 2
    source = calculation_scope(kit)
    if source is None:
        return [] if named_group else None
    heading, includes_vat = source
    required = set(_HARD_TOKENS.findall(name))
    year = _project_year(name, heading)
    if year in required:
        required.remove(year)
    elif not named_group:
        return None
    if not includes_vat or any(not title for _, title in items):
        return []

    gross = grounded_value(row.fact_amount, row)
    if gross is None or not gross.is_finite() or gross <= 0:
        return []
    net = grounded_value(row.fact_amount_net, row) if row.fact_amount_net is not None else None
    if net is None:
        evidence = row.fact_amount.evidence
        if evidence is None or not _UPD_GROSS.search(evidence.quote):
            return []
    elif not net.is_finite() or not 0 < net < gross:
        return []

    candidates = [
        (item.id, grounded_value(item.amount, item))
        for item, title in (named if named_group else items)
        if required <= set(_HARD_TOKENS.findall(title))
    ]
    result = find_subset(gross, candidates, max_states=_SUMMARY_MAX_STATES)
    if result.status != "unique" or (not named_group and len(result.ids) != len(items)):
        return []
    return _sum_links("calc_act", row.id, result.ids)


def _link_planned_summary(
    kit: Kit,
    row: ActRow | FinTableRow,
    name: str,
    kind: _LinkKind,
    ordinary: Sequence[tuple[str, str]],
    threshold: float,
) -> list[Link] | None:
    """Подтверждает явный диапазон пунктов по общей работе и сопоставимому плану."""
    if not name:
        # Перед диапазоном может стоять порядковый номер самой строки.
        # При неизвестном названии он не доказывает пару с одним пунктом.
        return [] if _range_bounds(row) is not None else None
    named = _SUMMARY_NAME.match(name)
    if named is None and not _PLANNED_NAME.match(name):
        return None
    bounds = _range_bounds(row)
    if bounds is None or any(
        ratio(_lemmatize(name), _lemmatize(candidate)) >= threshold for _, candidate in ordinary
    ):
        return None
    owner_kind = "fin_table" if isinstance(row, FinTableRow) else "act"
    if not any(
        segment.kind == owner_kind
        and segment.doc_id == row.doc_id
        and segment.page_from <= row.page_from <= row.page_to <= segment.page_to
        for segment in kit.segments
    ):
        return None
    source = calculation_scope(kit)
    if source is None:
        return []
    heading, _ = source
    year = _project_year(name, heading)
    items = _numbered_range(kit.work_items, bounds, by_project=year is not None)
    if not items:
        return []
    scope = (
        {word for word in _lemmatize(named[1] or "").split() if word.isalpha() and len(word) > 2}
        if named is not None
        else set()
    )
    required = set(_HARD_TOKENS.findall(name)) - {year}
    for item in items:
        title = (grounded_value(item.name, item) or "").lower()
        if not title or not required <= set(_HARD_TOKENS.findall(title)):
            return []
        if year is None and (len(scope) < 2 or not scope <= set(_lemmatize(title).split())):
            return []

    # Обе плановые суммы относятся к калькуляции договора. Валюта факта и
    # сумма к зачёту финансовой строки в этой сверке не используются.
    target = grounded_value(row.plan_amount, row)
    if target is None or not target.is_finite() or target <= 0:
        return []
    result = find_subset(
        target,
        [(item.id, grounded_value(item.amount, item)) for item in items],
        max_states=_SUMMARY_MAX_STATES,
    )
    if result.status != "unique" or len(result.ids) != len(items):
        return []
    return _sum_links(kind, row.id, result.ids)


def _range_bounds(row: ActRow | FinTableRow) -> tuple[str, int, int] | None:
    """Читает диапазон из номера либо из отдельной графы перед названием работы."""
    number = canonical_number(row.number, row)
    if number is None:
        return None
    match = _RANGE_NUMBER.fullmatch(number)
    if match is None:
        evidence = row.evidence
        if (
            evidence is None
            or evidence.doc_id != row.doc_id
            or not (row.page_from <= evidence.page <= row.page_to)
        ):
            return None
        match = _RANGE_ROW.match(evidence.quote)
        if match is None or point_number(match["ordinal"]) != point_number(number):
            return None
    prefix, _, first = match["first"].rpartition(".")
    last_prefix, _, last = match["last"].rpartition(".")
    if prefix == last_prefix and int(first) < int(last):
        return prefix, int(first), int(last)
    return None


def _numbered_range(
    items: list[WorkItem], bounds: tuple[str, int, int], *, by_project: bool
) -> list[WorkItem]:
    """Требует полный диапазон, сохраняя принадлежность к одному пункту."""
    prefix, first, last = bounds
    direct: list[tuple[int, WorkItem]] = []
    local: list[tuple[int, WorkItem]] = []
    for item in items:
        number = point_number(canonical_number(item.number, item))
        if number is None or re.fullmatch(_POINT, number) is None:
            continue
        parent, _, child = number.rpartition(".")
        position = int(child)
        if first <= position <= last:
            if parent == prefix:
                direct.append((position, item))
            elif not parent:
                local.append((position, item))
    # ТЗ может указывать полный подпункт, а калькуляция того же проекта
    # печатать локальные номера. Такой переход допустим для всей калькуляции.
    chosen = local if not direct and by_project and len(local) == len(items) else direct
    if len(chosen) != last - first + 1 or len({pos for pos, _ in chosen}) != len(chosen):
        return []
    return [item for _, item in chosen]


def _sum_links(kind: _LinkKind, row_id: str, item_ids: tuple[str, ...]) -> list[Link]:
    """Записывает группу с отчётной строкой слева и позициями справа."""
    return [
        Link(kind=kind, left_id=row_id, right_id=item_id, method="sum", score=1)
        for item_id in item_ids
    ]


def _project_year(name: str, heading: str) -> str | None:
    """Проверяет общее название проекта с годом в заголовке калькуляции.

    Убирает только вводную часть названия комплекса. Совпадения последних
    слов перед годом недостаточно, поскольку они могут задавать место и дату.

    Args:
        name: Название комплекса из УПД.
        heading: Текст до первой позиции калькуляции.

    Returns:
        Подтверждённый год или None.
    """
    words = _WORDS.findall(name)[2:]  # После «комплекс работ» или «комплекс услуг».
    years = [word for word in words if _YEAR.fullmatch(word)]
    if len(years) != 1 or years[0] not in heading:
        return None
    subject = _project_lemmas(words)
    while subject and subject[0] in _PROJECT_INTRO:
        subject.pop(0)
    if subject and subject[-1] in {"год", "г"}:
        subject.pop()
    if sum(word.isalpha() and len(word) > 2 for word in subject) < 2:
        return None
    tokens = _project_lemmas(_WORDS.findall(heading))
    if any(tokens[i : i + len(subject)] == subject for i in range(len(tokens))):
        return years[0]
    return None


def _project_lemmas(words: list[str]) -> list[str]:
    """Приводит варианты «в» и «на» перед типом мероприятия к одной форме.

    Args:
        words: Слова названия проекта или заголовка в исходном порядке.

    Returns:
        Леммы в исходном порядке с сохранением типа мероприятия и его названия.
    """
    lemmas = [_lemmatize(word) for word in words]
    for index in range(1, len(lemmas)):
        if lemmas[index] in _EVENT_TYPES and lemmas[index - 1] == "в":
            lemmas[index - 1] = "на"
    return lemmas


def _describe(row: _Row) -> tuple[_Key, str]:
    """Выделяет жёсткие токены до морфологического разбора названия.

    Args:
        row: Строка калькуляции или отчётного документа.

    Returns:
        Ключ из канонического номера и жёстких токенов названия, а также
        подтверждённое название. Жёсткие токены включают числа, одиночные
        латинские буквы и буквенно-цифровые коды с латинскими буквами.
    """
    number = canonical_number(row.number, row)
    name = (grounded_value(row.name, row) or "").lower()
    return (number, tuple(sorted(_HARD_TOKENS.findall(name)))), name


def _pick_by_name(
    name: str, candidates: list[tuple[str, str]], threshold: float
) -> tuple[str, float] | None:
    """Выбирает единственный вариант, прошедший порог сходства лемм.

    Повторы слов сохраняются. Если порог прошли несколько позиций,
    разница в длине уточнений не позволяет надёжно выбрать одну из них.

    Args:
        name: Наименование строки отчётного документа.
        candidates: Идентификаторы и названия допустимых позиций калькуляции.
        threshold: Минимальное сходство по шкале от 0 до 100.

    Returns:
        Идентификатор позиции и оценка от 0 до 1 либо None при отсутствии
        однозначной связи.
    """
    source = _lemmatize(name)
    if not source:
        return None

    selected = None
    for item_id, candidate in candidates:
        target = _lemmatize(candidate)
        if not target:
            continue
        score = ratio(source, target)
        if score < threshold:
            continue
        if selected is not None:
            return None
        selected = (item_id, score / 100)
    return selected


def _lemmatize(name: str) -> str:
    """Подготавливает полную последовательность лемм для RapidFuzz.

    Args:
        name: Наименование в нижнем регистре.

    Returns:
        Отсортированные леммы всех слов с сохранением повторов.
    """
    words = _WORDS.findall(name)
    if not words:
        return ""
    analyzer = _morphology()
    return " ".join(sorted(analyzer.parse(word)[0].normal_form for word in words))


@cache
def _morphology() -> MorphAnalyzer:
    """Загружает русский словарь при первом лексическом сравнении.

    Returns:
        Общий морфологический анализатор процесса.
    """
    from pymorphy3 import MorphAnalyzer

    return MorphAnalyzer(lang="ru")
