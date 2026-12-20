"""Оценка качества: одна команда на все пакеты (раздел 8 архитектуры).

Запуск: `uv run python -m eval.run data/original/` или `uv run python -m eval.run data/synthetic/`.

Настоящие пакеты берутся из `eval/kits.yaml` и общего эталона `eval/gold/findings.yaml`:
комплект собирается из договора и папки пакета. Сгенерированные комплекты
лежат каждый в своей папке со своим `gold.yaml`. Пакет без единого эталонного
замечания считается принятым. Запись на принятом пакете подтверждена, если её
сверили с документами и внесли в находки сверх эталона (`extra_findings`).

Команда прогоняет конвейер по каждому пакету и печатает полноту и точность
с интервалом Уилсона по трём наборам записей, разбивку по типам, договорам
и ядру, таблицу «найдено, пропущено, лишнее», неоднозначные пары и записи
сверх эталона для ручного разбора, неподтверждённые записи принятых пакетов
для сверки с документами, таблицу «проверка → режим → найдено из эталона»
для калибровки, время по стадиям на страницу с оценкой для комплекта
в 500 страниц и сверку с порогами раздела 8.
Ключ `--runs N` повторяет прогон N раз с `LLM_CACHE=off` и добавляет разброс
метрик и долю стабильных замечаний. Код возврата 0, если пороги пройдены, 1, если
нет, 2, если прогон какого-то пакета не выполнен.

По первому прогону команда также печатает долю совпавших полей извлечения против
эталона извлечения (`eval/gold/extraction/`), долю значений без цитаты, точность
и полноту связей на наборе пар (`eval/gold/pairs.yaml`). Порогов у этих
метрик в разделе 8 нет, на итог они не влияют. Без эталона раздел сообщает,
что эталон не найден.
"""

import argparse
import os
import shutil
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from auditor import llm, pipeline
from auditor.checks import registry
from auditor.config import RuleConfig, load_rules
from auditor.models import Finding, Kit, Report
from auditor.report.kinds import document_kinds
from eval import extraction, matching
from eval.detection import (
    SET_TITLES,
    SETS,
    Gold,
    KitEval,
    SetMetrics,
    by_check,
    load_gold,
    load_gold_records,
    records,
    report_lists,
    summarize,
    unconfirmed,
)
from eval.stats import spread

ROOT = Path(__file__).resolve().parents[1]
KITS_FILE = ROOT / "eval" / "kits.yaml"
GOLD_FILE = ROOT / "eval" / "gold" / "findings.yaml"
EXTRACTION_DIR = ROOT / "eval" / "gold" / "extraction"
PAIRS_FILE = ROOT / "eval" / "gold" / "pairs.yaml"
MISMATCH_LIMIT = 30
"""Сколько несовпадений извлечения печатать; остальные сводятся в одну строку."""

STABILITY_THRESHOLD = 0.9
"""Доля стабильных замечаний, ниже которой прогон не пройден (раздел 8)."""

MIN_FOUND_FINDINGS = 8
"""Порог найденного эталона по списку «Замечания» на пакетах с ошибками.

Ментор считает обнаружение только по списку «Замечания» (чек-пойнт 15 декабря).
Порог `common.min_found` из настроек остаётся порогом по обоим спискам. Значение 8:
прогноз калибровки 8.6 (10 в каждом из шести прогонов) минус допустимый разброс 2.
"""

CORE_SPREAD = 2
"""Сколько замечаний ядра может различаться между худшим и лучшим прогоном."""

PAGES_ESTIMATE = 500
"""Комплект, для которого пересчитывается время (средний комплект заказчика 300–500 страниц)."""

TARGET_MINUTES = 30
"""Цель заказчика: комплект в 500 страниц проверяется не дольше 30 минут."""

LIST_TITLES = {"findings": "«Замечания»", "manual": "«Проверить вручную»"}
"""Название списка отчёта по полю `bucket`."""

PLACE_LABELS = {
    "act": "акт",
    "upd": "УПД",
    "invoice": "счёт",
    "content_report": "СО",
    "fin_report": "ФО",
}
"""Документ записи для списка сверки."""

__all__ = [
    "accepted_review",
    "assemble",
    "discover",
    "load_gold_records",
    "main",
    "run_kit",
    "stability",
    "thresholds",
    "timings",
]


@dataclass(frozen=True)
class KitSource:
    """Пакет для оценки: имя из эталона, файлы комплекта, эталон и признак принятого."""

    name: str
    paths: tuple[Path, ...]
    gold: list[Gold]
    extra: list[Gold]
    accepted: bool
    entry: dict[str, Any] | None = None


def discover(root: Path, *, kits_file: Path | None, gold_file: Path | None) -> list[KitSource]:
    """Находит пакеты для оценки.

    Если в подпапках `root` лежат `gold.yaml`, это сгенерированные комплекты:
    каждая подпапка становится пакетом со своим эталоном. Иначе пакеты берутся
    из `kits_file`, а эталон из `gold_file`.

    Args:
        root: Корень данных.
        kits_file: Таблица «пакет эталона → файлы комплекта».
        gold_file: Общий эталон в формате 2.1.

    Returns:
        Пакеты по порядку имени.
    """
    synthetic = sorted(path.parent for path in root.glob("*/gold.yaml")) if root.is_dir() else []
    if synthetic:
        sources = []
        for folder in synthetic:
            gold, extra = load_gold(folder / "gold.yaml")
            sources.append(KitSource(folder.name, (folder,), gold, extra, accepted=not gold))
        return sources
    if kits_file is None or gold_file is None:
        raise FileNotFoundError(f"В {root} нет комплектов с gold.yaml, а таблица пакетов не задана")
    entries = yaml.safe_load(kits_file.read_text(encoding="utf-8")) or {}
    gold, extra = load_gold(gold_file)
    sources = []
    for name in sorted(entries):
        entry = entries[name]
        paths = (root / entry["contract"], root / entry["package"])
        sources.append(
            KitSource(
                name,
                paths,
                [g for g in gold if g.kit == name],
                [g for g in extra if g.kit == name],
                accepted=bool(entry.get("accepted", False)),
                entry=entry,
            )
        )
    return sources


def assemble(root: Path, entry: dict[str, Any], target: Path) -> Path:
    """Собирает комплект из договора, допсоглашений и папки пакета во временную папку.

    Файлы копируются: имена и порядок файлов системе не важны. Допсоглашения
    из необязательного поля `amendments` кладутся рядом с договором; если файла
    нет, печатается предупреждение и комплект собирается без него.

    Args:
        root: Корень данных.
        entry: Запись `kits.yaml` с полями `contract`, `package` и
            необязательным `amendments` (список путей).
        target: Папка комплекта; пересоздаётся.

    Returns:
        Папка комплекта.

    Raises:
        FileNotFoundError: Файла договора или папки пакета нет.
    """
    contract, package = root / entry["contract"], root / entry["package"]
    for path in (contract, package):
        if not path.exists():
            raise FileNotFoundError(f"Нет {path}: поправьте путь в eval/kits.yaml")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(package, target / "package")
    shutil.copy2(contract, target / contract.name)
    for relative in entry.get("amendments") or []:
        amendment = root / relative
        if amendment.exists():
            shutil.copy2(amendment, target / amendment.name)
        else:
            print(f"eval: нет допсоглашения {amendment}, комплект без него", file=sys.stderr)
    return target


def run_kit(kit_dir: Path, out_dir: Path, rules_path: Path | None) -> tuple[Report, Kit]:
    """Прогоняет конвейер по одному комплекту.

    Args:
        kit_dir: Папка комплекта.
        out_dir: Каталог вывода прогона.
        rules_path: Файл настроек или `None`.

    Returns:
        Отчёт и комплект из записанного `kit.json`.
    """
    report = pipeline.run(kit_dir, out_dir, rules_path=rules_path)
    kit = Kit.model_validate_json(
        (out_dir / report.kit_id / "kit.json").read_text(encoding="utf-8")
    )
    return report, kit


def stability(runs: Sequence[Sequence[KitEval]], set_name: str = "both") -> float:
    """Считает долю стабильных замечаний по прогонам.

    Для каждого пакета берутся отпечатки замечаний выбранного набора:
    пересечение по всем прогонам делится на объединение. Числители и знаменатели
    складываются по пакетам.

    Args:
        runs: Прогоны; в каждом пакеты в одном порядке.
        set_name: `both` для обоих списков отчёта, `findings` для списка «Замечания».

    Returns:
        Доля от 0 до 1; 1, если замечаний не было ни в одном прогоне.
    """
    common = union = 0
    for kits in zip(*runs, strict=True):
        sets = [{f.id for f in records(kit.report, set_name)} for kit in kits]
        common += len(set.intersection(*sets))
        union += len(set.union(*sets))
    return common / union if union else 1.0


def thresholds(
    runs: Sequence[Sequence[KitEval]], min_found: int, min_found_findings: int = MIN_FOUND_FINDINGS
) -> list[tuple[str, bool, str]]:
    """Сверяет прогоны с порогами раздела 8 архитектуры.

    Пороги считаются по обоим спискам отчёта, кроме первого и последнего: они про
    список «Замечания». На принятых пакетах в нём не должно быть неподтверждённых
    записей; подтверждённая запись совпала с находкой сверх эталона.
    Берётся худший прогон.

    Args:
        runs: Прогоны; в каждом пакеты в одном порядке.
        min_found: Порог `common.min_found` из настроек, по обоим спискам.
        min_found_findings: Порог найденного по списку «Замечания».

    Returns:
        Тройки «название порога, пройден ли, пояснение».
    """
    noise: list[int] = []
    confirmed: list[int] = []
    for kits in runs:
        accepted = [(kit, records(kit.report, "findings")) for kit in kits if kit.accepted]
        missed = sum(len(unconfirmed(kit, chosen)) for kit, chosen in accepted)
        noise.append(missed)
        confirmed.append(sum(len(chosen) for _, chosen in accepted) - missed)
    worst = max(range(len(runs)), key=lambda index: noise[index])
    summaries = [summarize(kits)["both"] for kits in runs]
    found = [s.found for s in summaries]
    found_findings = [summarize(kits)["findings"].found for kits in runs]
    core = [s.core[0] for s in summaries]
    share = stability(runs)
    return [
        (
            "принятые пакеты без неподтверждённых замечаний",
            noise[worst] == 0,
            "неподтверждённых записей в списке «Замечания» на принятых пакетах: "
            f"{noise[worst]}, подтверждённых: {confirmed[worst]}",
        ),
        (
            "устойчивость не ниже 90 %",
            share >= STABILITY_THRESHOLD,
            f"стабильных замечаний {share:.0%}",
        ),
        (
            "разброс полноты по ядру не больше двух",
            max(core) - min(core) <= CORE_SPREAD,
            f"найдено по ядру от {min(core)} до {max(core)}",
        ),
        (
            "найдено на пакетах с ошибками",
            min(found) >= max(min_found, 1),
            f"найдено эталонных от {min(found)} до {max(found)}, порог {min_found}; "
            "прогон без находок не пройден",
        ),
        (
            "найдено в списке «Замечания» на пакетах с ошибками",
            min(found_findings) >= max(min_found_findings, 1),
            f"найдено эталонных от {min(found_findings)} до {max(found_findings)}, "
            f"порог {min_found_findings}",
        ),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """Прогоняет оценку и печатает таблицы.

    Args:
        argv: Аргументы без имени команды; `None` означает `sys.argv[1:]`.

    Returns:
        0, если пороги пройдены; 1, если не пройдены; 2, если прогон пакета не выполнен.
    """
    parser = argparse.ArgumentParser(prog="python -m eval.run", description="Оценка качества.")
    parser.add_argument("root", type=Path, help="data/original/ или data/synthetic/")
    parser.add_argument("--out", type=Path, default=Path("out") / "eval", help="каталог прогонов")
    parser.add_argument("--rules", type=Path, help="файл настроек вместо rules/rules.yaml")
    parser.add_argument("--kits", type=Path, default=KITS_FILE, help="таблица пакетов")
    parser.add_argument("--gold", type=Path, default=GOLD_FILE, help="эталон замечаний")
    parser.add_argument(
        "--extraction-gold", type=Path, default=EXTRACTION_DIR, help="папка эталона извлечения"
    )
    parser.add_argument("--pairs", type=Path, default=PAIRS_FILE, help="набор пар сопоставления")
    parser.add_argument(
        "--runs", type=int, default=1, help="повторить прогон N раз с LLM_CACHE=off"
    )
    parser.add_argument(
        "--min-found-findings",
        type=int,
        default=MIN_FOUND_FINDINGS,
        help="порог найденного по списку «Замечания»",
    )
    args = parser.parse_args(argv)

    sources = discover(args.root, kits_file=args.kits, gold_file=args.gold)
    runs: list[list[KitEval]] = []
    try:
        with _cache_off(args.runs > 1):
            for number in range(1, args.runs + 1):
                runs.append(_run_all(sources, args.root, args.out / f"run{number}", args.rules))
    except (pipeline.PipelineError, FileNotFoundError) as error:
        print(f"eval: {error}", file=sys.stderr)
        return 2

    rules = load_rules(args.rules)
    modes = {check: rules.checks.get(check, RuleConfig()).mode for check in registry.REGISTRY}
    checks = thresholds(runs, rules.common.min_found, args.min_found_findings)
    sections = _extraction(runs[0], args.extraction_gold) + _matching(runs[0], args.pairs)
    print(_format(runs, checks, sections, modes))
    return 0 if all(passed for _, passed, _ in checks) else 1


def _run_all(
    sources: Sequence[KitSource], root: Path, out_dir: Path, rules: Path | None
) -> list[KitEval]:
    """Прогоняет все пакеты один раз.

    Args:
        sources: Пакеты.
        root: Корень данных.
        out_dir: Каталог этого прогона.
        rules: Файл настроек или `None`.

    Returns:
        Прогоны пакетов по порядку.
    """
    kits = []
    for source in sources:
        kit_dir = source.paths[0]
        if source.entry is not None:
            kit_dir = assemble(root, source.entry, out_dir / "kits" / source.name)
        try:
            report, kit = run_kit(kit_dir, out_dir, rules)
        except pipeline.PipelineError as error:
            raise pipeline.PipelineError(f"пакет {source.name}: {error}") from error
        kinds = document_kinds(kit)
        kits.append(
            KitEval(source.name, source.gold, source.extra, report, kinds, source.accepted, kit)
        )
    return kits


@contextmanager
def _cache_off(enabled: bool) -> Iterator[None]:
    """Выключает чтение ответов модели из кеша на время повторных прогонов.

    Args:
        enabled: Выключать ли кеш; при одном прогоне кеш остаётся как в `.env`.
    """
    if not enabled:
        yield
        return
    previous = os.environ.get("LLM_CACHE")
    os.environ["LLM_CACHE"] = "off"
    llm.set_client(None)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("LLM_CACHE", None)
        else:
            os.environ["LLM_CACHE"] = previous
        llm.set_client(None)


def _format(
    runs: Sequence[Sequence[KitEval]],
    checks: list[tuple[str, bool, str]],
    sections: Sequence[str] = (),
    modes: dict[str, str] | None = None,
) -> str:
    """Собирает текст отчёта об оценке.

    Метрики по пакетам, разбивки, таблица проверок и списки для ручного разбора
    берутся из первого прогона; при нескольких прогонах добавляются разброс
    и устойчивость.

    Args:
        runs: Прогоны.
        checks: Результат сверки с порогами.
        sections: Строки разделов извлечения и сопоставления; идут перед порогами.
        modes: Режим каждой проверки из настроек; `None`, если настройки не читались.

    Returns:
        Текст в Markdown.
    """
    first = summarize(runs[0])
    lines = [f"# Оценка: пакетов {len(runs[0])}, прогонов {len(runs)}", ""]
    lines += [
        "## Обнаружение",
        "",
        "| Набор | Полнота | Точность | Точность со сверх эталона | Записей | На принятых |",
        "|---|---|---|---|---|---|",
    ]
    for name in SETS:
        m = first[name]
        lines.append(
            f"| {SET_TITLES[name]} | {_share(m.found, m.gold_total, m.recall)} | "
            f"{_share(m.found, m.records, m.precision)} | "
            f"{_share(m.found + m.extra, m.records, m.precision_extra)} | "
            f"{m.records} | {m.accepted_records} |"
        )
    main_set = first["both"]
    lines += [
        "",
        "### Найдено, пропущено, лишнее (оба списка)",
        "",
        "| Пакет | Найдено | Пропущено | Лишнее |",
        "|---|---|---|---|",
    ]
    lines += [f"| {kit} | {a} | {b} | {c} |" for kit, (a, b, c) in main_set.per_kit.items()]
    lines += ["", "### Разбивка (оба списка)", ""]
    lines.append(f"- Ядро: найдено {main_set.core[0]} из {main_set.core[1]}")
    lines += [f"- Тип {key}: {a} из {b}" for key, (a, b) in main_set.by_type.items()]
    lines += [f"- Договор {key}: {a} из {b}" for key, (a, b) in main_set.by_contract.items()]
    lines += _manual_review(main_set)
    review = accepted_review(runs[0])
    lines += ["", "### Записи на принятых пакетах для сверки с документами", ""]
    lines += review or ["Неподтверждённых записей на принятых пакетах нет."]
    lines += _check_table(runs[0], modes or {})
    lines += timings(runs)
    if len(runs) > 1:
        lines += _spread(runs)
    lines += sections
    lines += ["", "## Пороги раздела 8", ""]
    lines += [f"- {'да ' if ok else 'нет'} {name}: {note}" for name, ok, note in checks]
    verdict = "ПРОЙДЕН" if all(ok for _, ok, _ in checks) else "НЕ ПРОЙДЕН"
    lines += ["", f"**Итог: {verdict}**"]
    return "\n".join(lines)


def _share(successes: int, total: int, interval: tuple[float, float] | None) -> str:
    """Записывает долю с интервалом Уилсона.

    Args:
        successes: Числитель.
        total: Знаменатель.
        interval: Интервал Уилсона или `None`.

    Returns:
        Строка вида «36/45 = 80 % (66–89 %)» или «нет данных».
    """
    if interval is None:
        return "нет данных"
    low, high = interval
    return f"{successes}/{total} = {successes / total:.0%} ({low:.0%}–{high:.0%})"


def _manual_review(metrics: SetMetrics) -> list[str]:
    """Перечисляет неоднозначные пары и записи сверх эталона для ручного разбора.

    Args:
        metrics: Метрики набора «оба списка».

    Returns:
        Строки раздела.
    """
    lines = ["", "### Для ручного разбора", ""]
    if not metrics.ambiguous and not metrics.unmatched:
        lines.append("Неоднозначных пар и записей сверх эталона нет.")
    for kit, gold, finding in metrics.ambiguous:
        lines.append(
            f"- {kit}: неоднозначная пара {gold.id} и {finding.check_id} ({finding.message})"
        )
    for kit, finding in metrics.unmatched:
        lines.append(f"- {kit}: сверх эталона {finding.check_id}: {finding.message}")
    return lines


def accepted_review(kits: Sequence[KitEval]) -> list[str]:
    """Перечисляет неподтверждённые записи принятых пакетов для сверки с документами.

    На калибровке участник команды сверяет каждую такую запись с документами:
    подтверждённая вносится в находки сверх эталона, остальные разбираются.
    Записи сверяются с находками сверх эталона отдельно в каждом списке отчёта
    и в режиме silent.

    Args:
        kits: Пакеты одного прогона.

    Returns:
        Строки вида «- d1_ok, «Замечания»: B02_rows, акт, стр. 2: текст».
    """
    lines = []
    for kit in kits:
        if not kit.accepted:
            continue
        for name, chosen in report_lists(kit.report):
            title = LIST_TITLES.get(name, name)
            lines += [
                f"- {kit.name}, {title}: {f.check_id}, {_place(f, kit.kinds)}: {f.message}"
                for f in unconfirmed(kit, chosen)
            ]
    return lines


def _place(finding: Finding, kinds: dict[str, str]) -> str:
    """Называет документ и страницу первой стороны записи с основанием."""
    for side in finding.compared:
        if side.evidence is not None:
            label = PLACE_LABELS.get(kinds.get(side.evidence.doc_id, ""), "документ")
            return f"{label}, стр. {side.evidence.page}"
    return "без основания"


def _check_table(kits: Sequence[KitEval], modes: dict[str, str]) -> list[str]:
    """Собирает таблицу «проверка → режим → найдено из эталона» для калибровки 8.6.

    Args:
        kits: Пакеты первого прогона.
        modes: Режим каждой проверки из настроек.

    Returns:
        Строки раздела.
    """
    lines = [
        "",
        "## Проверки: режим и найденное из эталона",
        "",
        "Записи считаются по обоим спискам отчёта и режиму silent вместе.",
        "",
        "| Проверка | Режим | Найдено из эталона | Закрыто вне своего кода | "
        "Записей на пакетах с ошибками | Записей на принятых | Из них не подтверждено |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {row.check} | {row.mode} | {row.found} из {row.gold_total} | {row.found_outside} | "
        f"{row.error_records} | {row.accepted_records} | {row.accepted_unconfirmed} |"
        for row in by_check(kits, modes)
    ]
    return lines


def timings(runs: Sequence[Sequence[KitEval]]) -> list[str]:
    """Собирает время по стадиям: всего, на страницу и на комплект в 500 страниц.

    Время стадии складывается по пакетам прогона, по прогонам берётся медиана.
    Число страниц считается по документам комплектов первого прогона. Оценка для
    500 страниц линейная: время на страницу, умноженное на 500. Если оценка выше
    цели заказчика, названа стадия, которая тратит больше всего времени.

    Args:
        runs: Прогоны.

    Returns:
        Строки раздела.
    """
    totals: dict[str, list[float]] = {}
    for kits in runs:
        per_run: dict[str, float] = {}
        for kit in kits:
            for stage, seconds in kit.report.timings.items():
                per_run[stage] = per_run.get(stage, 0.0) + seconds
        for stage, seconds in per_run.items():
            totals.setdefault(stage, []).append(seconds)
    medians = {stage: spread(values)[1] for stage, values in totals.items()}
    pages = _pages(runs[0])
    lines = ["", "## Время по стадиям", ""]
    if not pages:
        lines += [f"- {stage}: {seconds:.1f} с" for stage, seconds in medians.items()]
        return [*lines, "", "Число страниц неизвестно: пересчёт на страницу не выполнен."]

    def minutes(seconds: float) -> float:
        return seconds / pages * PAGES_ESTIMATE / 60

    lines += [
        f"| Стадия | Всего, с | На страницу, с | На {PAGES_ESTIMATE} страниц, мин |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {stage} | {seconds:.1f} | {seconds / pages:.3f} | {minutes(seconds):.1f} |"
        for stage, seconds in medians.items()
    ]
    total = sum(medians.values())
    lines += [
        "",
        f"- Всего: {total:.1f} с на {pages} страниц, оценка для {PAGES_ESTIMATE} страниц "
        f"{minutes(total):.1f} мин при цели заказчика {TARGET_MINUTES} мин "
        "(линейный пересчёт по числу страниц).",
    ]
    if medians and minutes(total) > TARGET_MINUTES:
        slowest = max(medians, key=lambda stage: medians[stage])
        lines.append(
            f"- Оценка выше цели: дольше всех стадия {slowest}, "
            f"{minutes(medians[slowest]):.1f} мин на {PAGES_ESTIMATE} страниц."
        )
    return lines


def _pages(kits: Sequence[KitEval]) -> int | None:
    """Считает страницы документов прогона; `None`, если комплект какого-то пакета неизвестен."""
    if any(kit.kit is None for kit in kits):
        return None
    return sum(len(document.pages) for kit in kits if kit.kit for document in kit.kit.documents)


def _spread(runs: Sequence[Sequence[KitEval]]) -> list[str]:
    """Собирает разброс полноты и точности по прогонам и устойчивость.

    Args:
        runs: Прогоны.

    Returns:
        Строки раздела.
    """
    lines = ["", "## Разброс по прогонам (мин / медиана / макс)", ""]
    summaries = [summarize(kits) for kits in runs]
    for name in SETS:
        recall = spread([s[name].recall_share for s in summaries])
        precision = spread([s[name].precision_share for s in summaries])
        lines.append(
            f"- {SET_TITLES[name]}: полнота {_triple(recall)}, точность {_triple(precision)}"
        )
    lines.append(
        f"- Устойчивость: стабильных замечаний {stability(runs):.0%} по обоим спискам, "
        f"{stability(runs, 'findings'):.0%} по списку «Замечания»"
    )
    return lines


def _extraction(kits: Sequence[KitEval], gold_dir: Path) -> list[str]:
    """Собирает раздел об извлечении: совпавшие поля и значения без цитаты.

    Args:
        kits: Пакеты первого прогона.
        gold_dir: Папка эталона извлечения.

    Returns:
        Строки раздела.
    """
    lines = ["", "## Извлечение", ""]
    runs = {kit.name: kit.kit for kit in kits if kit.kit is not None}
    ungrounded = [extraction.ungrounded_counts(kit) for kit in runs.values()]
    without, values = sum(a for a, _ in ungrounded), sum(b for _, b in ungrounded)
    share = f"{without / values:.0%}" if values else "нет данных"
    lines.append(f"Значений без цитаты (`ungrounded`): {without} из {values}, {share}.")
    gold = extraction.load_extraction_gold(gold_dir)
    if not gold:
        return [*lines, "", f"Эталон извлечения не найден в {gold_dir}."]
    results = {
        name: extraction.evaluate_extraction(gold[name], runs[name])
        for name in sorted(gold)
        if name in runs
    }
    if not results:
        return [
            *lines,
            "",
            f"Пакетов эталона извлечения ({', '.join(sorted(gold))}) нет среди прогнанных.",
        ]
    lines += ["", "| Пакет | Совпало полей | Не найдено сущностей |", "|---|---|---|"]
    for name, result in results.items():
        fields = f"{result.matched}/{result.total} = {result.share:.0%}"
        lines.append(f"| {name} | {fields} | {len(result.missing)} |")
    total = extraction.merge(list(results.values()))
    lines += ["", f"- Всего: {total.matched}/{total.total} = {total.share:.0%}"]
    lines += [f"- {kind}: {a} из {b}" for kind, (a, b) in sorted(total.by_type.items())]
    misses = [
        f"- {name}: не найдена {key}" for name, result in results.items() for key in result.missing
    ]
    misses += [
        f"- {name}: {item.entity} {item.field}: "
        f"эталон {_shown(item.expected)}, система {_shown(item.actual)}"
        for name, result in results.items()
        for item in result.mismatches
    ]
    if misses:
        lines += ["", "### Несовпадения извлечения", "", *misses[:MISMATCH_LIMIT]]
        if len(misses) > MISMATCH_LIMIT:
            lines.append(f"- и ещё {len(misses) - MISMATCH_LIMIT}")
    return lines


def _shown(value: Any) -> str:
    """Записывает значение поля для списка несовпадений; пустое значение как «нет»."""
    return "нет" if value is None or value == [] else str(value)


def _matching(kits: Sequence[KitEval], pairs_file: Path) -> list[str]:
    """Собирает раздел о сопоставлении: связи системы на наборе пар.

    Args:
        kits: Пакеты первого прогона.
        pairs_file: Файл набора пар.

    Returns:
        Строки раздела.
    """
    lines = ["", "## Сопоставление", ""]
    pairs = matching.load_pairs(pairs_file)
    if not pairs:
        return [*lines, f"Набор пар не найден в {pairs_file}."]
    result = matching.evaluate_pairs(pairs, {k.name: k.kit for k in kits if k.kit is not None})
    if not result.total:
        return [*lines, "Пар для прогнанных пакетов в наборе нет."]
    tp, fn, fp = result.true_positive, result.false_negative, result.false_positive
    lines += [
        "| Пар | Полнота | Точность | Ложные связи на трудных |",
        "|---|---|---|---|",
        f"| {result.total} | {_share(tp, tp + fn, result.recall)} | "
        f"{_share(tp, tp + fp, result.precision)} | "
        f"{result.hard_false_positive} из {result.hard_total} |",
    ]
    if result.unresolved:
        lines += ["", "Позиции пар, которых нет в комплекте:", ""]
        lines += [f"- {item}" for item in result.unresolved]
    return lines


def _triple(values: tuple[float, float, float]) -> str:
    """Записывает минимум, медиану и максимум долями."""
    return " / ".join(f"{value:.0%}" for value in values)


if __name__ == "__main__":
    sys.exit(main())
