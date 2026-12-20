"""Оценка обнаружения: сопоставление замечаний системы с эталоном и метрики.

Правила из раздела 8 архитектуры:

- Замечание системы закрывает эталонное, если совпали пакет, проверка, документ
  и страница с допуском ±1. Проверка эталона (`B01`) сравнивается с началом
  идентификатора проверки системы (`B01_totals`); у эталона вне ядра вместо
  проверки сравнивается тип. Эталон без страницы сравнивается только
  по документу. Страницей замечания системы считается страница любой стороны
  сравнения, документом документ той же стороны.
- Сопоставление один к одному: одно замечание системы закрывает одно эталонное.
  При нескольких кандидатах берётся ближайшая страница, остальные пары уходят
  в список неоднозначных для ручного разбора.
- Замечание системы, не закрывшее эталонное, сверяется с находками сверх
  эталона (`extra_findings`): такие засчитываются в точность с их учётом.
- Наборы записей считаются отдельно: список «Замечания», оба списка отчёта
  и записи режима silent.
- Таблица проверок (`by_check`) нужна калибровке 8.6: по каждой проверке режим,
  найденные эталонные замечания и записи на пакетах с ошибками и на принятых.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from auditor.models import Finding, Kit, Report
from eval.stats import wilson

DOC_KINDS = {
    "акт": "act",
    "упд": "upd",
    "счёт": "invoice",
    "со": "content_report",
    "фо": "fin_report",
}
"""Документ эталона и вид документа системы (`report/kinds.py`)."""

SETS = ("findings", "both", "silent")
"""Наборы записей: список «Замечания», оба списка отчёта, записи silent."""

SET_TITLES = {
    "findings": "Список «Замечания»",
    "both": "Оба списка отчёта",
    "silent": "Записи silent",
}


@dataclass(frozen=True)
class Gold:
    """Эталонное замечание; `pages` пуст, если замечание относится ко всему документу."""

    id: str
    kit: str
    doc: str
    pages: tuple[int, ...]
    type: str
    core: bool
    check_id: str | None
    text: str


@dataclass(frozen=True)
class Match:
    """Пара «эталонное замечание, замечание системы» и расстояние по страницам."""

    gold: Gold
    finding: Finding
    distance: int


@dataclass
class KitMatching:
    """Результат сопоставления одного набора записей одного пакета."""

    matched: list[Match] = field(default_factory=list)
    missed: list[Gold] = field(default_factory=list)
    extra_confirmed: list[Match] = field(default_factory=list)
    unmatched: list[Finding] = field(default_factory=list)
    ambiguous: list[tuple[Gold, Finding]] = field(default_factory=list)


@dataclass(frozen=True)
class KitEval:
    """Прогон одного пакета: эталон, отчёт системы и виды документов по `doc_id`.

    Комплект `kit` нужен оценке извлечения и сопоставления; его нет в разборе
    обнаружения по готовым отчётам.
    """

    name: str
    gold: list[Gold]
    extra: list[Gold]
    report: Report
    kinds: dict[str, str]
    accepted: bool
    kit: Kit | None = None


@dataclass(frozen=True)
class CheckRow:
    """Строка таблицы «проверка → режим → найдено из эталона».

    `gold_total` и `found` считают эталонные замечания с тем же кодом проверки
    (`B02` у `B02_rows`), `found_outside` закрытые эталонные другого кода или вне
    ядра. Записи считаются по обоим спискам отчёта и режиму silent вместе.
    """

    check: str
    mode: str
    gold_total: int
    found: int
    found_outside: int
    error_records: int
    accepted_records: int
    accepted_unconfirmed: int


NO_CHECK = "нет проверки"
"""Режим в таблице проверок для кода эталона, у которого нет проверки."""


@dataclass
class SetMetrics:
    """Метрики одного набора записей по всем пакетам.

    `recall`, `precision` и `precision_extra` хранят интервал Уилсона,
    `core`, `by_type` и `by_contract` пары «найдено, всего эталонных».
    """

    found: int = 0
    missed: int = 0
    extra: int = 0
    beyond: int = 0
    records: int = 0
    accepted_records: int = 0
    gold_total: int = 0
    recall: tuple[float, float] | None = None
    precision: tuple[float, float] | None = None
    precision_extra: tuple[float, float] | None = None
    core: tuple[int, int] = (0, 0)
    by_type: dict[str, tuple[int, int]] = field(default_factory=dict)
    by_contract: dict[str, tuple[int, int]] = field(default_factory=dict)
    per_kit: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    ambiguous: list[tuple[str, Gold, Finding]] = field(default_factory=list)
    unmatched: list[tuple[str, Finding]] = field(default_factory=list)

    @property
    def recall_share(self) -> float:
        """Полнота точечной оценкой: найдено из всех эталонных."""
        return self.found / self.gold_total if self.gold_total else 0.0

    @property
    def precision_share(self) -> float:
        """Точность точечной оценкой: найдено из всех записей набора."""
        return self.found / self.records if self.records else 0.0


def gold_from_record(record: dict[str, Any]) -> Gold:
    """Читает одну запись эталона в формате 2.1.

    Args:
        record: Запись с полями `id`, `kit`, `doc`, `page`, `type`, `core`, `check_id`, `text`.
            `page` бывает числом, списком чисел или `null`.

    Returns:
        Эталонное замечание.
    """
    page = record.get("page")
    pages = tuple(page) if isinstance(page, list) else (() if page is None else (int(page),))
    check = record.get("check_id")
    return Gold(
        id=str(record["id"]),
        kit=str(record["kit"]),
        doc=str(record["doc"]),
        pages=tuple(int(p) for p in pages),
        type=str(record["type"]),
        core=bool(record.get("core", False)),
        check_id=str(check) if check else None,
        text=str(record.get("text", "")),
    )


def load_gold_records(records: Iterable[dict[str, Any]]) -> list[Gold]:
    """Читает список записей эталона.

    Args:
        records: Записи в формате 2.1.

    Returns:
        Эталонные замечания по порядку.
    """
    return [gold_from_record(record) for record in records]


def load_gold(path: Path) -> tuple[list[Gold], list[Gold]]:
    """Читает эталон из файла.

    Понимает оба формата: общий эталон (`eval/gold/findings.yaml`) это словарь
    с ключами `findings` и `extra_findings`, эталон генератора
    (`data/synthetic/*/gold.yaml`) это простой список записей.

    Args:
        path: Файл эталона.

    Returns:
        Эталонные замечания и находки сверх эталона.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if isinstance(data, dict):
        return load_gold_records(data.get("findings") or []), load_gold_records(
            data.get("extra_findings") or []
        )
    return load_gold_records(data), []


def records(report: Report, set_name: str) -> list[Finding]:
    """Выбирает записи набора из отчёта.

    Args:
        report: Отчёт прогона.
        set_name: `findings`, `both` или `silent`.

    Returns:
        Записи набора по порядку.
    """
    if set_name == "findings":
        return [f for f in report.findings if f.bucket == "findings"]
    if set_name == "both":
        return list(report.findings)
    return list(report.silent)


def match_kit(
    gold: Sequence[Gold], extra: Sequence[Gold], findings: Sequence[Finding], kinds: dict[str, str]
) -> KitMatching:
    """Сопоставляет замечания системы с эталоном одного пакета один к одному.

    Args:
        gold: Эталонные замечания пакета.
        extra: Находки сверх эталона этого пакета.
        findings: Записи одного набора.
        kinds: Виды документов по `doc_id`.

    Returns:
        Совпавшие пары, пропущенные эталонные, подтверждённые находки сверх
        эталона, лишние записи и неоднозначные пары.
    """
    result = KitMatching()
    _assign(gold, findings, kinds, result.matched, result.ambiguous)
    used = {id(m.finding) for m in result.matched}
    result.missed = [g for g in gold if g.id not in {m.gold.id for m in result.matched}]
    rest = [f for f in findings if id(f) not in used]
    _assign(extra, rest, kinds, result.extra_confirmed, [])
    confirmed = {id(m.finding) for m in result.extra_confirmed}
    result.unmatched = [f for f in rest if id(f) not in confirmed]
    return result


def summarize(kits: Sequence[KitEval]) -> dict[str, SetMetrics]:
    """Считает метрики каждого набора записей по всем пакетам.

    Args:
        kits: Прогоны пакетов.

    Returns:
        Метрики по имени набора из `SETS`.
    """
    summary = {name: SetMetrics() for name in SETS}
    for set_name, metrics in summary.items():
        by_type: dict[str, list[int]] = {}
        by_contract: dict[str, list[int]] = {}
        core = [0, 0]
        extra_found = 0
        for kit in kits:
            chosen = records(kit.report, set_name)
            matching = match_kit(kit.gold, kit.extra, chosen, kit.kinds)
            found_ids = {m.gold.id for m in matching.matched}
            metrics.found += len(matching.matched)
            metrics.missed += len(matching.missed)
            metrics.records += len(chosen)
            metrics.gold_total += len(kit.gold)
            metrics.beyond += len(matching.unmatched)
            extra_found += len(matching.extra_confirmed)
            if kit.accepted:
                metrics.accepted_records += len(chosen)
            metrics.per_kit[kit.name] = (
                len(matching.matched),
                len(matching.missed),
                len(matching.unmatched),
            )
            metrics.ambiguous.extend((kit.name, g, f) for g, f in matching.ambiguous)
            metrics.unmatched.extend((kit.name, f) for f in matching.unmatched)
            contract = kit.name.split("_")[0]
            for g in kit.gold:
                hit = int(g.id in found_ids)
                _add(by_type, g.type, hit)
                _add(by_contract, contract, hit)
                if g.core:
                    core[0] += hit
                    core[1] += 1
        metrics.extra = extra_found
        metrics.core = (core[0], core[1])
        metrics.by_type = {key: (v[0], v[1]) for key, v in sorted(by_type.items())}
        metrics.by_contract = {key: (v[0], v[1]) for key, v in sorted(by_contract.items())}
        metrics.recall = wilson(metrics.found, metrics.gold_total)
        metrics.precision = wilson(metrics.found, metrics.records)
        metrics.precision_extra = wilson(metrics.found + extra_found, metrics.records)
    return summary


def all_records(report: Report) -> list[Finding]:
    """Возвращает все записи отчёта: оба списка и записи режима silent."""
    return [*report.findings, *report.silent]


def report_lists(report: Report) -> list[tuple[str, list[Finding]]]:
    """Делит записи отчёта на списки: «Замечания», «Проверить вручную» и silent.

    Args:
        report: Отчёт прогона.

    Returns:
        Пары «список, записи» в порядке `findings`, `manual`, `silent`.
    """
    return [
        ("findings", [f for f in report.findings if f.bucket == "findings"]),
        ("manual", [f for f in report.findings if f.bucket != "findings"]),
        ("silent", list(report.silent)),
    ]


def unconfirmed(kit: KitEval, chosen: Sequence[Finding]) -> list[Finding]:
    """Находит записи пакета, которые не закрыли ни эталонное, ни находку сверх эталона.

    Args:
        kit: Прогон пакета.
        chosen: Записи пакета, которые нужно проверить.

    Returns:
        Неподтверждённые записи по порядку.
    """
    return match_kit(kit.gold, kit.extra, chosen, kit.kinds).unmatched


def by_check(kits: Sequence[KitEval], modes: dict[str, str]) -> list[CheckRow]:
    """Собирает таблицу «проверка → режим → найдено из эталона» для калибровки.

    Записи берутся из обоих списков и режима silent: правило, которое пока
    считает молча, тоже показывает, что оно нашло бы.

    Args:
        kits: Прогоны пакетов.
        modes: Режим каждой зарегистрированной проверки из настроек.

    Returns:
        Строки по порядку идентификатора: проверки из `modes`, проверки из записей
        и коды эталона, для которых проверки нет. Неподтверждённые записи принятых
        пакетов сверяются с находками сверх эталона отдельно в каждом списке
        (`report_lists`), как в пороге раздела 8.
    """
    gold_codes = Counter(g.check_id for kit in kits for g in kit.gold if g.check_id)
    found: Counter[str] = Counter()
    outside: Counter[str] = Counter()
    error_records: Counter[str] = Counter()
    accepted_records: Counter[str] = Counter()
    accepted_unconfirmed: Counter[str] = Counter()
    for kit in kits:
        chosen = all_records(kit.report)
        matching = match_kit(kit.gold, kit.extra, chosen, kit.kinds)
        for match in matching.matched:
            check = match.finding.check_id
            if match.gold.check_id == _code(check):
                found[check] += 1
            else:
                outside[check] += 1
        (accepted_records if kit.accepted else error_records).update(f.check_id for f in chosen)
        if kit.accepted:
            for _, listed in report_lists(kit.report):
                accepted_unconfirmed.update(f.check_id for f in unconfirmed(kit, listed))
    checks = set(modes) | set(error_records) | set(accepted_records)
    covered = {_code(check) for check in checks}
    rows = [
        CheckRow(
            check=check,
            mode=modes.get(check, NO_CHECK),
            gold_total=gold_codes[_code(check)],
            found=found[check],
            found_outside=outside[check],
            error_records=error_records[check],
            accepted_records=accepted_records[check],
            accepted_unconfirmed=accepted_unconfirmed[check],
        )
        for check in checks
    ]
    rows += [
        CheckRow(code, NO_CHECK, total, 0, 0, 0, 0, 0)
        for code, total in gold_codes.items()
        if code not in covered
    ]
    return sorted(rows, key=lambda row: row.check)


def _code(check_id: str) -> str:
    """Код проверки из таблицы ядра: `B02` у `B02_rows`."""
    return check_id.split("_")[0]


def _add(table: dict[str, list[int]], key: str, hit: int) -> None:
    """Прибавляет к строке разбивки одно эталонное замечание.

    Args:
        table: Разбивка «ключ → [найдено, всего]».
        key: Тип или договор.
        hit: 1, если замечание найдено, иначе 0.
    """
    row = table.setdefault(key, [0, 0])
    row[0] += hit
    row[1] += 1


def _assign(
    gold: Sequence[Gold],
    findings: Sequence[Finding],
    kinds: dict[str, str],
    matched: list[Match],
    ambiguous: list[tuple[Gold, Finding]],
) -> None:
    """Назначает пары жадно, от ближайшей страницы к дальней.

    Args:
        gold: Эталонные замечания.
        findings: Замечания системы.
        kinds: Виды документов по `doc_id`.
        matched: Сюда добавляются назначенные пары.
        ambiguous: Сюда добавляются пары-кандидаты, которые проиграли ближайшей.
    """
    candidates = []
    for g_index, g in enumerate(gold):
        for f_index, f in enumerate(findings):
            distance = _distance(g, f, kinds)
            if distance is not None:
                candidates.append((distance, g_index, f_index, Match(g, f, distance)))
    candidates.sort(key=lambda item: item[:3])
    used_gold: set[int] = set()
    used_findings: set[int] = set()
    for _, g_index, f_index, match in candidates:
        if g_index in used_gold or f_index in used_findings:
            ambiguous.append((match.gold, match.finding))
            continue
        used_gold.add(g_index)
        used_findings.add(f_index)
        matched.append(match)


def _distance(gold: Gold, finding: Finding, kinds: dict[str, str]) -> int | None:
    """Проверяет, может ли замечание системы закрыть эталонное, и считает расстояние.

    Args:
        gold: Эталонное замечание.
        finding: Замечание системы.
        kinds: Виды документов по `doc_id`.

    Returns:
        Наименьшее расстояние по страницам среди подходящих сторон сравнения
        (0, если у эталона нет страницы); `None`, если пара невозможна.
    """
    if gold.check_id is not None:
        if _code(finding.check_id) != gold.check_id:
            return None
    elif finding.type != gold.type:
        return None
    wanted = DOC_KINDS.get(gold.doc)
    best: int | None = None
    for side in finding.compared:
        evidence = side.evidence
        if evidence is None or kinds.get(evidence.doc_id) != wanted:
            continue
        if not gold.pages:
            return 0
        distance = min(abs(evidence.page - page) for page in gold.pages)
        if distance <= 1 and (best is None or distance < best):
            best = distance
    return best
