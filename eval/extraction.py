"""Оценка извлечения: доля совпавших полей против эталона извлечения и доля значений без цитаты.

Правила из раздела 8 архитектуры. Сущность системы находится по ключу
«вид сущности, номер строки или номер документа»; у шапки документа ключом
служит вид документа. Поле совпало, если нормализованные значения равны.
Не найденная сущность считается несовпадением всех её полей.

Эталон лежит в `eval/gold/extraction/`: в каждом
файле поле `kit` и списки сущностей по имени класса (`DocHeader`, `WorkItem`,
`ActRow`, `FinTableRow`, `PrimaryDoc`, `LaborStatement`) с полями как в моделях.
Один пакет можно описать несколькими файлами.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from auditor import normalize
from auditor.models import DateRange, DocHeader, Entity, Kit, PrimaryDoc, Sourced

ENTITIES = {
    "DocHeader": "headers",
    "WorkItem": "work_items",
    "ActRow": "act_rows",
    "FinTableRow": "fin_rows",
    "PrimaryDoc": "primary_docs",
    "LaborStatement": "labor_statements",
}
"""Вид сущности в эталоне и список `Kit`, где её искать."""

NUMBER_FIELDS = {"number", "contract_number"}
"""Поля-номера: сравниваются после `normalize_number`, без регистра и точки в конце."""

SKIP_FIELDS = {"primary_doc_id"}
"""Поля эталона, которые не сравниваются: внутренние ссылки системы."""


@dataclass(frozen=True)
class Mismatch:
    """Несовпавшее поле: сущность, поле, ожидаемое и полученное значение."""

    entity: str
    field: str
    expected: Any
    actual: Any


@dataclass
class ExtractionResult:
    """Итог сравнения одного пакета или суммы пакетов."""

    matched: int = 0
    total: int = 0
    by_type: dict[str, tuple[int, int]] = field(default_factory=dict)
    mismatches: list[Mismatch] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def share(self) -> float:
        """Доля совпавших полей; 0, если полей нет."""
        return self.matched / self.total if self.total else 0.0


def load_extraction_gold(folder: Path) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Читает эталон извлечения из всех YAML папки.

    Args:
        folder: Папка эталона, обычно `eval/gold/extraction/`.

    Returns:
        Списки сущностей по пакету и виду сущности; пусто, если папки нет.
    """
    gold: dict[str, dict[str, list[dict[str, Any]]]] = {}
    if not folder.is_dir():
        return gold
    for path in sorted([*folder.glob("*.yaml"), *folder.glob("*.yml")]):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        kit = gold.setdefault(str(data.get("kit", path.stem)), {})
        for kind, items in data.items():
            if kind in ENTITIES and isinstance(items, list):
                kit.setdefault(kind, []).extend(items)
    return gold


def entity_key(raw: Any) -> str:
    """Приводит номер строки или документа к ключу сравнения.

    Args:
        raw: Номер как в эталоне или в значении системы.

    Returns:
        Номер после `normalize_number`, в нижнем регистре, без точки в конце.
        Пустая строка, если номера нет.
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    try:
        text = normalize.normalize_number(text)
    except ValueError:
        pass
    return text.casefold().rstrip(".")


def evaluate_extraction(gold: dict[str, list[dict[str, Any]]], kit: Kit) -> ExtractionResult:
    """Сравнивает эталон извлечения одного пакета с комплектом системы.

    Args:
        gold: Списки эталонных сущностей по виду.
        kit: Комплект из `kit.json` прогона.

    Returns:
        Совпавшие и все поля, разбивка по видам, несовпадения и ненайденные сущности.
    """
    result = ExtractionResult()
    for kind, items in sorted(gold.items()):
        free = [
            (_system_key(kind, entity, index), entity)
            for index, entity in enumerate(getattr(kit, ENTITIES[kind]), 1)
        ]
        found_by_kind = [0, 0]
        for index, expected in enumerate(items, 1):
            key = _gold_key(kind, expected, index)
            position = next((i for i, (k, _) in enumerate(free) if k == key), None)
            names = [name for name in expected if name not in SKIP_FIELDS]
            found_by_kind[1] += len(names)
            if position is None:
                result.missing.append(f"{kind}:{key}")
                continue
            actual = free.pop(position)[1]
            for name in names:
                ok = _equal(name, expected[name], _actual_value(actual, name))
                found_by_kind[0] += int(ok)
                if not ok:
                    result.mismatches.append(
                        Mismatch(f"{kind}:{key}", name, expected[name], _actual_value(actual, name))
                    )
        result.by_type[kind] = (found_by_kind[0], found_by_kind[1])
        result.matched += found_by_kind[0]
        result.total += found_by_kind[1]
    return result


def ungrounded_counts(kit: Kit) -> tuple[int, int]:
    """Считает извлечённые значения без подтверждённой цитаты.

    Args:
        kit: Комплект.

    Returns:
        Число значений `ungrounded` и число значений со статусом `grounded`
        или `ungrounded`.
    """
    statuses = [value.status for value in _sourced(kit) if value.status != "absent"]
    return statuses.count("ungrounded"), len(statuses)


def ungrounded_share(kit: Kit) -> float:
    """Считает долю извлечённых значений без подтверждённой цитаты.

    Args:
        kit: Комплект.

    Returns:
        Доля `ungrounded` среди значений со статусом `grounded` или `ungrounded`;
        0, если таких значений нет.
    """
    ungrounded, total = ungrounded_counts(kit)
    return ungrounded / total if total else 0.0


def merge(results: list[ExtractionResult]) -> ExtractionResult:
    """Складывает итоги нескольких пакетов.

    Args:
        results: Итоги пакетов.

    Returns:
        Сумма полей и разбивок; списки несовпадений склеены.
    """
    total = ExtractionResult()
    for result in results:
        total.matched += result.matched
        total.total += result.total
        total.mismatches.extend(result.mismatches)
        total.missing.extend(result.missing)
        for kind, (matched, count) in result.by_type.items():
            before = total.by_type.get(kind, (0, 0))
            total.by_type[kind] = (before[0] + matched, before[1] + count)
    return total


def _gold_key(kind: str, item: dict[str, Any], index: int) -> str:
    """Ключ эталонной сущности.

    Args:
        kind: Вид сущности.
        item: Поля сущности из эталона.
        index: Порядковый номер сущности этого вида в эталоне, с 1.

    Returns:
        Вид документа у шапки, порядковый номер у справки к ведомости, номер
        у остальных. У первички перед номером стоит её вид, а без номера
        берётся дата документа.
    """
    if kind == "DocHeader":
        return str(item.get("kind", ""))
    if kind == "LaborStatement":
        return str(index)
    number = entity_key(item.get("number"))
    if kind != "PrimaryDoc":
        return number
    when = _date(item.get("doc_date"))
    return f"{item.get('kind')}:{number or f'@{when}'}"


def _system_key(kind: str, entity: Entity, index: int) -> str:
    """Ключ сущности системы по тем же правилам, что у эталона.

    Args:
        kind: Вид сущности.
        entity: Сущность из комплекта.
        index: Порядковый номер сущности в своём списке комплекта, с 1.

    Returns:
        Ключ, сравнимый с ключом `_gold_key`.
    """
    if isinstance(entity, DocHeader):
        return entity.kind
    if kind == "LaborStatement":
        return str(index)
    number = getattr(entity, "number", None)
    key = entity_key(number.value if isinstance(number, Sourced) else None)
    if not isinstance(entity, PrimaryDoc):
        return key
    return f"{entity.kind}:{key or f'@{entity.doc_date.value}'}"


def _actual_value(entity: Entity, name: str) -> Any:
    """Достаёт значение поля сущности системы в виде, удобном для сравнения.

    Args:
        entity: Сущность системы.
        name: Имя поля эталона.

    Returns:
        Значение `Sourced` (или `None` при `absent`), значение обычного поля,
        список страниц первички из `page_from` и `page_to`.
    """
    if name == "pages" and not hasattr(entity, "pages"):
        return list(range(entity.page_from, entity.page_to + 1))
    value = getattr(entity, name, None)
    return _plain(value)


def _plain(value: Any) -> Any:
    """Снимает обёртку `Sourced` и раскладывает вложенные модели в словари."""
    if isinstance(value, Sourced):
        return _plain(value.value) if value.status != "absent" else None
    if isinstance(value, DateRange):
        return value
    if isinstance(value, BaseModel):
        return {name: _plain(getattr(value, name)) for name in type(value).model_fields}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _equal(name: str, expected: Any, actual: Any) -> bool:
    """Сравнивает значение эталона со значением системы после нормализации.

    Args:
        name: Имя поля; номера сравниваются как номера.
        expected: Значение эталона из YAML.
        actual: Значение системы.

    Returns:
        Истина, если значения совпали. Пустое значение эталона совпадает
        с пустым значением системы.
    """
    if expected is None or expected == []:
        return actual is None or actual == []
    if actual is None:
        return False
    if name in NUMBER_FIELDS:
        return entity_key(expected) == entity_key(actual)
    if isinstance(actual, DateRange):
        return (
            isinstance(expected, dict)
            and _date(expected.get("start")) == actual.start
            and _date(expected.get("end")) == actual.end
        )
    if isinstance(actual, Decimal):
        return _decimal(expected) == actual
    if isinstance(actual, date):
        return _date(expected) == actual
    if isinstance(actual, list):
        return _equal_lists(expected, actual)
    if isinstance(actual, dict):
        return isinstance(expected, dict) and all(
            _equal(key, value, actual.get(key)) for key, value in expected.items()
        )
    return _text(expected) == _text(actual)


def _equal_lists(expected: Any, actual: list[Any]) -> bool:
    """Сравнивает списки по порядку: страницы, ссылки на документы, строки справки."""
    if not isinstance(expected, list) or len(expected) != len(actual):
        return False
    return all(_equal("item", e, a) for e, a in zip(expected, actual, strict=True))


def _decimal(raw: Any) -> Decimal | None:
    """Читает число эталона: «3000.00», 3000 или «3 000,00»."""
    try:
        return Decimal(str(raw).replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return None


def _date(raw: Any) -> date | None:
    """Читает дату эталона: объект даты YAML или строку «2025-11-30»."""
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        return None


def _text(value: Any) -> str:
    """Приводит текст к сравнимому виду: без лишних пробелов и регистра."""
    return " ".join(str(value).split()).casefold()


def _sourced(value: Any) -> Iterator[Sourced]:
    """Обходит комплект и выдаёт все значения `Sourced` извлечённых сущностей."""
    if isinstance(value, Kit):
        for attribute in ("meta", *ENTITIES.values(), "sections", "figures"):
            yield from _sourced(getattr(value, attribute))
        return
    if isinstance(value, Sourced):
        yield value
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _sourced(getattr(value, name))
    elif isinstance(value, list):
        for item in value:
            yield from _sourced(item)
