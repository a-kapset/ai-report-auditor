"""Конвейер аудита: запускает стадии по очереди и пишет машинный вывод.

Полный прогон идёт от папки с PDF: разбор, классификация, извлечение,
сопоставление, проверки, отчёт. Прогон по готовому `kit.json` запускает только
проверки и отчёт: связи берутся из файла, модель не вызывается.

Стадии вызываются через свои модули (`ingest.parse`, `checks.run` и так далее)
в момент прогона. Поэтому тест подменяет любую стадию через `monkeypatch`,
а стадия, которой ещё нет, даёт понятную ошибку `PipelineError` до начала работы.

Исключение составляет сопоставление: без `match.link` комплект идёт дальше без
связей. Конвейер пишет предупреждение в журнал `auditor.pipeline` и событие
`stage_missing` в `run.jsonl`, а проверки, которым нужны связи, реестр отправляет
в пропуски с причиной «нет связей между документами». Так прогоны на пакетах
(оценка, калибровка) работают до влития задачи 5.1.
"""

import json
import logging
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml
from pydantic import ValidationError

from auditor import checks, classify, config, extract, ingest, llm, match, report
from auditor.models import Kit, Report
from auditor.report.machine import write_findings_json, write_kit_json

log = logging.getLogger("auditor.pipeline")
"""Журнал конвейера: начало и конец каждой стадии с полями `stage`, `stage_event`, `seconds`."""


class PipelineError(Exception):
    """Прогон нельзя выполнить: неверный вход или стадия ещё не написана."""


def run(
    kit_dir: Path | None,
    out_dir: Path,
    *,
    rules_path: Path | None = None,
    kit_json: Path | None = None,
) -> Report:
    """Прогоняет комплект через конвейер и пишет результат в `<out_dir>/<kit_id>/`.

    Задаётся ровно один источник: `kit_dir` для полного прогона или `kit_json`
    для проверок и отчёта на готовом комплекте. В папку комплекта пишутся
    `kit.json` (сразу после сопоставления, до проверок), `findings.csv` и другие
    файлы стадии отчёта, затем `findings.json` и журнал `run.jsonl`. В журнал
    попадают и вызовы модели этого прогона из журнала клиента модели.

    Args:
        kit_dir: Папка комплекта. PDF ищутся во всех вложенных папках, другие файлы пропускаются.
        out_dir: Каталог вывода; папка комплекта создаётся внутри него.
        rules_path: Файл настроек; `None` означает `rules/rules.yaml`,
            путь по умолчанию выбирает `config.load_rules`.
        kit_json: Готовый `kit.json` со связями.

    Returns:
        Отчёт прогона, тот же, что записан в `findings.json`.

    Raises:
        PipelineError: Задано ноль или два источника, папки или файла нет, в папке нет PDF,
            `kit.json` или файл настроек не читается или не проходит схему, нужная стадия
            ещё не написана. Отсутствие `match.link` ошибкой не считается.
    """
    journal = _Journal()
    llm_log = llm.journal_path()
    llm_offset = llm_log.stat().st_size if llm_log.is_file() else 0
    load_rules = _stage(config, "load_rules")
    check = _stage(checks, "run")
    try:
        rules = load_rules(rules_path)
    except (OSError, ValueError, yaml.YAMLError) as error:
        name = rules_path or "rules/rules.yaml"
        raise PipelineError(f"Настройки {name} не читаются: {error}") from error
    kit = _read_kit(kit_dir, kit_json, journal)

    kit_out = out_dir / kit.kit_id
    kit_out.mkdir(parents=True, exist_ok=True)
    write_kit_json(kit, kit_out / "kit.json")

    with journal.stage("checks"):
        result = check(kit, rules)
    audit_report = Report(
        kit_id=kit.kit_id,
        created_at=datetime.now(UTC),
        model=_model_name(),
        findings=list(result.findings),
        silent=list(result.silent),
        skipped=list(result.skipped),
        timings=dict(journal.timings),
    )
    with journal.stage("report"):
        report.write(audit_report, kit, kit_out, rules)
    audit_report = audit_report.model_copy(update={"timings": dict(journal.timings)})

    for finding in audit_report.silent:
        journal.event("silent", finding=finding.model_dump(mode="json"))
    for skipped in audit_report.skipped:
        journal.event("skipped", check_id=skipped.check_id, reason=skipped.reason)
    journal.events.extend(_llm_events(llm_log, llm_offset))
    write_findings_json(audit_report, kit_out / "findings.json")
    journal.write(kit_out / "run.jsonl")
    return audit_report


def _read_kit(kit_dir: Path | None, kit_json: Path | None, journal: "_Journal") -> Kit:
    """Получает комплект из единственного заданного источника.

    Args:
        kit_dir: Папка комплекта для полного прогона или `None`.
        kit_json: Готовый `kit.json` или `None`.
        journal: Журнал прогона.

    Returns:
        Комплект со связями.

    Raises:
        PipelineError: Задано ноль или два источника либо источник не читается.
    """
    if kit_json is not None and kit_dir is None:
        return _load_kit(kit_json)
    if kit_dir is not None and kit_json is None:
        return _build_kit(kit_dir, journal)
    raise PipelineError("Нужен ровно один источник комплекта: папка с PDF или файл kit.json.")


def _build_kit(kit_dir: Path, journal: "_Journal") -> Kit:
    """Собирает комплект из папки с PDF: разбор, классификация, извлечение, сопоставление.

    Все функции стадий ищутся до разбора: если какой-то нет, прогон
    останавливается сразу, а не после долгого OCR. Без `match.link` прогон
    идёт дальше без связей: стадия `match` остаётся в журнале, но связи не строит.

    Args:
        kit_dir: Папка комплекта.
        journal: Журнал прогона, в него пишется время стадий.

    Returns:
        Комплект, в котором `links` заполнены результатом `match.link`;
        пустые, если стадии сопоставления ещё нет.

    Raises:
        PipelineError: Папки нет, в ней нет PDF или стадия разбора, классификации
            либо извлечения ещё не написана.
    """
    parse = _stage(ingest, "parse")
    split = _stage(classify, "split")
    extract_kit = _stage(extract, "run")
    link = getattr(match, "link", None)

    if not kit_dir.is_dir():
        raise PipelineError(f"Папка комплекта {kit_dir} не найдена.")
    pdfs = sorted(
        path for path in kit_dir.rglob("*") if path.is_file() and path.suffix.lower() == ".pdf"
    )
    if not pdfs:
        raise PipelineError(f"В папке {kit_dir} нет PDF.")

    with journal.stage("ingest"):
        docs = [parse(path) for path in pdfs]
    with journal.stage("classify"):
        segments = split(docs)
    with journal.stage("extract"):
        kit: Kit = extract_kit(docs, segments)
    with journal.stage("match"):
        if callable(link):
            links = link(kit)
        else:
            links = []
            log.warning(
                "Стадия match.link ещё не написана: связи не строятся, "
                "проверки по связям попадут в пропуски."
            )
            journal.event("stage_missing", stage="match", function="match.link")
    return kit.model_copy(update={"links": list(links)})


def _load_kit(path: Path) -> Kit:
    """Читает готовый комплект из `kit.json`.

    Args:
        path: Путь к `kit.json`.

    Returns:
        Комплект вместе со связями из файла.

    Raises:
        PipelineError: Файл не читается или не проходит схему `Kit`.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise PipelineError(f"Не удалось прочитать {path}: {error.strerror or error}.") from error
    try:
        return Kit.model_validate_json(text)
    except ValidationError as error:
        first = error.errors()[0]
        place = ".".join(str(part) for part in first["loc"]) or "корень"
        raise PipelineError(
            f"{path} не проходит схему Kit: ошибок {error.error_count()}, "
            f"первая в поле {place}: {first['msg']}."
        ) from error


def _stage(module: ModuleType, name: str) -> Callable[..., Any]:
    """Находит функцию стадии в её модуле.

    Args:
        module: Модуль стадии, например `auditor.ingest`.
        name: Имя функции по сигнатурам раздела 5 архитектуры.

    Returns:
        Функция стадии.

    Raises:
        PipelineError: Функции в модуле нет: задача этой стадии ещё не влита.
    """
    func = getattr(module, name, None)
    if not callable(func):
        raise PipelineError(f"Стадия {module.__name__}.{name} ещё не написана.")
    return func


def _llm_events(path: Path, offset: int) -> list[dict[str, Any]]:
    """Читает вызовы модели, которые клиент дописал в свой журнал за этот прогон.

    Args:
        path: Журнал клиента модели.
        offset: Размер журнала в байтах в начале прогона.

    Returns:
        Записи вызовов с полем `event` равным `llm`; пустой список, если вызовов не было.
    """
    if not path.is_file():
        return []
    with path.open("rb") as file:
        file.seek(offset)
        text = file.read().decode("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _model_name() -> str:
    """Возвращает имя модели для поля `Report.model`.

    Имя берётся из настроек `config.load_settings()`: переменная окружения
    `LLM_MODEL` важнее строки файла `.env`. Без обеих возвращается пустая строка.
    """
    return config.load_settings().llm_model


class _Journal:
    """Журнал прогона: время стадий и события для `run.jsonl`.

    Каждое событие записывается отдельной строкой JSON с меткой времени в UTC
    и полем `event`: `stage` (время стадии), `silent` (запись молчаливой проверки),
    `skipped` (пропущенная проверка), `llm` (вызов модели из журнала клиента 1.3),
    `stage_missing` (стадии сопоставления ещё нет, прогон идёт без связей).
    События идут в порядке времени.
    """

    def __init__(self) -> None:
        self.timings: dict[str, float] = {}
        self.events: list[dict[str, Any]] = []

    @contextmanager
    def stage(self, name: str) -> Generator[None]:
        """Замеряет время стадии и записывает его в `timings` и в журнал.

        Если стадия упала, время не записывается: исключение уходит дальше.
        Начало и конец стадии пишутся и в журнал `auditor.pipeline`: по нему
        оболочка (задача 6.2) показывает ход прогона.

        Args:
            name: Имя стадии, ключ в `Report.timings`.
        """
        log.info("Стадия %s: начало", name, extra={"stage": name, "stage_event": "start"})
        start = time.perf_counter()
        yield
        seconds = time.perf_counter() - start
        self.timings[name] = seconds
        self.event("stage", stage=name, seconds=round(seconds, 3))
        log.info(
            "Стадия %s: %.2f с",
            name,
            seconds,
            extra={"stage": name, "stage_event": "end", "seconds": seconds},
        )

    def event(self, kind: str, **fields: Any) -> None:
        """Добавляет событие в журнал.

        Args:
            kind: Вид события, значение поля `event`.
            **fields: Остальные поля события; значения должны сериализоваться в JSON.
        """
        self.events.append({"ts": datetime.now(UTC).isoformat(), "event": kind, **fields})

    def write(self, path: Path) -> None:
        """Записывает журнал в файл, по событию на строку.

        Args:
            path: Путь к `run.jsonl`.
        """
        events = sorted(self.events, key=lambda event: event.get("ts", ""))
        lines = (json.dumps(event, ensure_ascii=False) for event in events)
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
