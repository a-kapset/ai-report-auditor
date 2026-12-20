"""Оценка сопоставления: точность и полнота связей на наборе пар.

Набор лежит в `eval/gold/pairs.yaml`:

```yaml
pairs:
  - kit: d1_err            # пакет эталона, как в eval/kits.yaml
    kind: calc_act         # calc_act | calc_fin | docref_primary
    left: "3"              # строка калькуляции или номер документа в ссылке ФО
    right: "3"             # строка акта или ФО, номер документа первички
    same: true             # одно и то же или нет
    hard: false            # трудный отрицательный: одна буква или один токен
```

Пара засчитывается по связям, которые построила система (`Kit.links`):
связь между найденными сущностями означает «одно и то же». Точность и полнота
считаются по всем парам, доля ложных связей отдельно на трудных отрицательных.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from auditor.models import Kit
from eval.extraction import entity_key
from eval.stats import wilson

SIDES = {
    "calc_act": ("work_items", "act_rows"),
    "calc_fin": ("work_items", "fin_rows"),
    "docref_primary": ("doc_refs", "primary_docs"),
}
"""Вид связи и списки, в которых ищутся левая и правая позиции."""


@dataclass
class PairsResult:
    """Итог по набору пар; `recall` и `precision` хранят интервал Уилсона."""

    true_positive: int = 0
    false_negative: int = 0
    false_positive: int = 0
    true_negative: int = 0
    hard_total: int = 0
    hard_false_positive: int = 0
    unresolved: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Число пар, у пакетов которых был прогон."""
        return self.true_positive + self.false_negative + self.false_positive + self.true_negative

    @property
    def recall(self) -> tuple[float, float] | None:
        """Полнота: найденные связи из всех одинаковых пар."""
        return wilson(self.true_positive, self.true_positive + self.false_negative)

    @property
    def precision(self) -> tuple[float, float] | None:
        """Точность: верные связи из всех связей по парам набора."""
        return wilson(self.true_positive, self.true_positive + self.false_positive)

    @property
    def precision_share(self) -> float:
        """Точность точечной оценкой."""
        linked = self.true_positive + self.false_positive
        return self.true_positive / linked if linked else 0.0


def load_pairs(path: Path) -> list[dict[str, Any]]:
    """Читает набор пар.

    Args:
        path: Файл набора, обычно `eval/gold/pairs.yaml`.

    Returns:
        Пары; пустой список, если файла нет.
    """
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("pairs", []) if isinstance(data, dict) else data)


def evaluate_pairs(pairs: list[dict[str, Any]], kits: dict[str, Kit]) -> PairsResult:
    """Сверяет связи системы с набором пар.

    Args:
        pairs: Пары набора.
        kits: Комплекты прогона по имени пакета; пары других пакетов пропускаются.

    Returns:
        Число верных и ложных связей, пропусков, трудных отрицательных
        и пар, позиции которых не нашлись в комплекте.
    """
    result = PairsResult()
    for item in pairs:
        kit = kits.get(str(item.get("kit")))
        if kit is None:
            continue
        kind = str(item["kind"])
        left = _find(kit, SIDES[kind][0], item.get("left"))
        right = _find(kit, SIDES[kind][1], item.get("right"))
        if left is None or right is None:
            result.unresolved.append(
                f"{item['kit']} {kind} {item.get('left')} → {item.get('right')}"
            )
        linked = (
            left is not None
            and right is not None
            and any(
                link.kind == kind and link.left_id == left and link.right_id == right
                for link in kit.links
            )
        )
        same, hard = bool(item.get("same")), bool(item.get("hard"))
        if same:
            result.true_positive += int(linked)
            result.false_negative += int(not linked)
        else:
            result.false_positive += int(linked)
            result.true_negative += int(not linked)
            if hard:
                result.hard_total += 1
                result.hard_false_positive += int(linked)
    return result


def _find(kit: Kit, attribute: str, number: Any) -> str | None:
    """Находит идентификатор позиции комплекта по номеру.

    Args:
        kit: Комплект.
        attribute: Список `Kit` или `doc_refs` для ссылок финансовой таблицы.
        number: Номер строки или документа из пары.

    Returns:
        `id` первой позиции с таким номером или `None`.
    """
    key = entity_key(number)
    if attribute == "doc_refs":
        items = [ref for row in kit.fin_rows for ref in row.doc_refs]
    else:
        items = list(getattr(kit, attribute))
    for item in items:
        if entity_key(item.number.value) == key and key:
            return item.id
    return None
