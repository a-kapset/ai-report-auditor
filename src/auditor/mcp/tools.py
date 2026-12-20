"""Инструменты агента-оператора: функции над папкой проекта и результатами прогонов.

Функции не зависят от протокола MCP: сервер из `server.py` только оборачивает их
и превращает `ToolInputError` в текст ошибки для агента. Пути от агента читаются
внутри корня проекта или каталога вывода, писать можно только в каталог вывода.

Прогон идёт отдельным процессом (`python -m auditor.mcp.job`): распознавание
текста может писать в стандартный вывод, а через него сервер говорит с агентом
по протоколу. Процесс пишет ход по стадиям в `<out>/.jobs/<номер>/events.jsonl`,
сервер читает этот файл. Одновременно идёт один прогон: разбор и OCR занимают
процессор целиком.
"""

import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit

import pymupdf
import yaml

from auditor.checks.registry import REGISTRY
from auditor.config import RULES_DIR, RuleConfig, Rules, load_rules, load_settings
from auditor.models import Finding, Kit, ParsedDocument, Report
from auditor.ui.runner import STAGE_LABELS, finding_images

LISTS = ("findings", "manual", "silent")
"""Списки записей прогона: два списка отчёта и записи проверок в режиме silent."""

RULE_CHOICES = {
    name: get_args(RuleConfig.model_fields[name].annotation)
    for name in ("mode", "bucket", "severity")
}
"""Допустимые значения полей проверки, которые агент меняет в копии настроек."""

PAGE_LIMIT = 200
"""Наибольшее число записей в одном ответе `list_findings`."""

LOG_TAIL = 20
"""Сколько последних строк журнала процесса показывать при сбое прогона."""

_NAME = re.compile(r"[\w.-]+")
"""Имя комплекта, метки прогона или файла настроек: без папок и пробелов."""

LOCAL_HOSTS = frozenset({"localhost", "llm", "host.docker.internal"})
"""Имена сервера модели на этой машине: `llm` у профиля `local-llm` в docker-compose.yml."""

CLOUD_HOSTS = ("openrouter.ai", "api.openai.com", "api.anthropic.com")
"""Облачные серверы моделей: документы уходят за пределы сети компании."""

PROBE_TIMEOUT = 120.0
"""Сколько секунд ждать пробный ответ модели в `check_model`."""


class ToolInputError(Exception):
    """Запрос агента нельзя выполнить; текст объясняет причину и следующий шаг."""


@dataclass
class _Job:
    """Прогон, запущенный сервером: процесс и его папка с событиями и журналом."""

    job_id: str
    folder: Path
    out_dir: Path
    kit: str
    mode: str
    process: subprocess.Popen[bytes]
    started: float
    started_at: str
    cancelled: bool = False


class Workspace:
    """Папка проекта, каталог вывода и прогоны, запущенные в этом сеансе.

    Args:
        root: Корень проекта: в нём лежат `data/`, `rules/` и `tests/fixtures/`.
        out: Каталог вывода; создаётся при первой записи.
    """

    def __init__(self, root: Path, out: Path) -> None:
        self.root = root.resolve()
        self.out = out.resolve()
        self.job_launcher: tuple[str, ...] = (sys.executable, "-m", "auditor.mcp.job")
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.Lock()
        self._cache: dict[Path, tuple[tuple[int, int], Report, Kit | None]] = {}

    # --- Окружение и комплекты ---

    def environment(self) -> dict[str, Any]:
        """Описывает окружение: сервер модели и его расположение, ключ, данные, прогоны.

        Ключ модели в ответ не попадает: сообщается только, задан ли он. Пустой ключ
        не ошибка: серверу без авторизации, например vLLM в сети компании, он не нужен.
        `warnings` называет настройки, с которыми прогон не пройдёт.

        Returns:
            Словарь с корнем проекта, каталогом вывода, точкой входа инструкций,
            настройками и расположением сервера модели, предупреждениями, наличием
            данных и текущим прогоном.
        """
        settings = load_settings(self.root / ".env")
        synthetic = self.root / "data" / "synthetic"
        running = self._running_job()
        return {
            "project": self.root.as_posix(),
            "out": self._show(self.out),
            "guide": "agent/START.md",
            "model": {
                "server": settings.llm_base_url,
                "location": server_location(settings.llm_base_url),
                "name": settings.llm_model,
                "key_set": bool(settings.llm_api_key),
                "provider_pinned": bool(settings.llm_provider),
                "cache": "on" if settings.llm_cache else "off",
            },
            "warnings": _setting_warnings(settings.llm_base_url, bool(settings.llm_provider)),
            "ocr_device": settings.ocr_device,
            "data": {
                "synthetic_kits": len(list(synthetic.glob("*/gold.yaml"))),
                "original_present": (self.root / "data" / "original").is_dir(),
            },
            "runs": len(self._runs()),
            "running_job": running.job_id if running else None,
        }

    def check_model(self) -> dict[str, Any]:
        """Отправляет модели системы один пробный запрос в обход кеша: связь, ключ, имя модели.

        Запрос идёт отдельным процессом `python -m auditor.llm` с `LLM_CACHE=off` и
        настройками из `.env`. Облачный сервер берёт за него плату за один короткий
        вопрос. Проверку делают перед первым полным прогоном, особенно у сервера
        компании в корпоративной сети: без VPN он недоступен.

        Returns:
            Признак успеха, сервер, его расположение, модель, время в секундах и ответ
            модели или текст ошибки.
        """
        settings = load_settings(self.root / ".env")
        result: dict[str, Any] = {
            "server": settings.llm_base_url,
            "location": server_location(settings.llm_base_url),
            "model": settings.llm_model,
        }
        started = time.monotonic()
        try:
            done = subprocess.run(
                [sys.executable, "-m", "auditor.llm"],
                cwd=self.root,
                env={**os.environ, "LLM_CACHE": "off", "PYTHONUTF8": "1"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=PROBE_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return result | {
                "ok": False,
                "seconds": round(time.monotonic() - started, 1),
                "error": f"Сервер модели не ответил за {PROBE_TIMEOUT:g} с.",
            }
        result["seconds"] = round(time.monotonic() - started, 1)
        if done.returncode == 0:
            return result | {"ok": True, "answer": done.stdout.strip()}
        lines = [line for line in done.stderr.splitlines() if line.strip()]
        error = lines[-1].removeprefix("Ошибка: ") if lines else f"код выхода {done.returncode}"
        return result | {"ok": False, "error": error}

    def list_kits(self, folder: str = "data") -> dict[str, Any]:
        """Находит папки с PDF: кандидаты в комплекты.

        Сгенерированный комплект (`data/synthetic/<имя>/`) готов к проверке.
        У документов заказчика договор и пакет лежат в разных папках, такой
        комплект собирают `assemble_kit`.

        Args:
            folder: Папка поиска внутри проекта или каталога вывода.

        Returns:
            Папки с числом PDF прямо в папке, числом страниц и признаком эталона `gold.yaml`.

        Raises:
            ToolInputError: Папки нет или она вне проекта.
        """
        base = self._path(folder)
        if not base.is_dir():
            raise ToolInputError(f"Папки {folder} нет.")
        folders = sorted({path.parent for path in _pdfs(base)})
        kits = []
        for directory in folders:
            pdfs = [path for path in directory.iterdir() if _is_pdf(path)]
            kits.append(
                {
                    "path": self._show(directory),
                    "pdf_files": len(pdfs),
                    "pages": _page_count(pdfs),
                    "gold": (directory / "gold.yaml").is_file(),
                }
            )
        return {"folder": self._show(base), "kits": kits}

    def assemble_kit(self, name: str, sources: list[str]) -> dict[str, Any]:
        """Собирает комплект из договора, допсоглашений и папки пакета в `<out>/kits/<имя>/`.

        Файлы копируются, исходные папки не меняются. Папка комплекта с тем же
        именем пересоздаётся. Конвейер ищет PDF и во вложенных папках, поэтому
        папка пакета копируется целиком.

        Args:
            name: Имя комплекта: буквы, цифры, «_», «-», «.».
            sources: PDF и папки внутри проекта.

        Returns:
            Путь собранного комплекта, число PDF и страниц.

        Raises:
            ToolInputError: Имя с папками, источника нет, источник не PDF и не папка,
                два источника с одним именем.
        """
        self._check_name(name, "Имя комплекта")
        if not sources:
            raise ToolInputError("Не названо ни одного источника: нужны договор и папка пакета.")
        paths = []
        for raw in sources:
            path = self._path(raw)
            if not path.exists():
                raise ToolInputError(f"Источника {raw} нет.")
            if not (path.is_dir() or _is_pdf(path)):
                raise ToolInputError(f"{raw}: в комплект идут только PDF и папки с PDF.")
            paths.append(path)
        names = Counter(path.name for path in paths)
        if repeated := [item for item, count in names.items() if count > 1]:
            raise ToolInputError(f"У источников одинаковые имена: {', '.join(repeated)}.")
        target = self._writable(self.out / "kits" / name)
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        for path in paths:
            if path.is_dir():
                shutil.copytree(path, target / path.name)
            else:
                shutil.copy2(path, target / path.name)
        pdfs = list(_pdfs(target))
        return {
            "path": self._show(target),
            "pdf_files": len(pdfs),
            "pages": _page_count(pdfs),
            "sources": [self._show(path) for path in paths],
        }

    # --- Прогоны ---

    def start_audit(
        self, kit: str, rules: str | None = None, label: str | None = None
    ) -> dict[str, Any]:
        """Запускает проверку комплекта отдельным процессом и сразу возвращает номер прогона.

        Папка с PDF даёт полный прогон: разбор, извлечение моделью, проверки
        и отчёт. Файл `kit.json` готового прогона даёт только проверки и отчёт,
        модель не вызывается.

        Args:
            kit: Папка комплекта или `kit.json`.
            rules: Файл настроек вместо `rules/rules.yaml`.
            label: Подпапка каталога вывода; без неё прогон пишет в `<out>/<kit_id>/`.

        Returns:
            Номер прогона, вид прогона, комплект, каталог вывода и число страниц.

        Raises:
            ToolInputError: Уже идёт прогон, комплекта нет, в папке нет PDF,
                файла настроек нет, метка с папками.
        """
        with self._lock:
            running = self._running_job()
            if running is not None:
                raise ToolInputError(
                    f"Уже идёт прогон {running.job_id}: дождитесь его (audit_status) "
                    "или остановите (cancel_audit)."
                )
            source = self._path(kit)
            if source.is_dir():
                pdfs = list(_pdfs(source))
                if not pdfs:
                    raise ToolInputError(f"В папке {kit} нет PDF.")
                mode, args, pages = "full", ["--kit", str(source)], _page_count(pdfs)
            elif source.is_file() and source.suffix.lower() == ".json":
                mode, args, pages = "kit_json", ["--kit-json", str(source)], None
            else:
                raise ToolInputError(f"{kit}: нужна папка комплекта с PDF или файл kit.json.")
            if rules is not None:
                rules_path = self._path(rules)
                if not rules_path.is_file():
                    raise ToolInputError(f"Файла настроек {rules} нет.")
                args += ["--rules", str(rules_path)]
            out_dir = self.out
            if label is not None:
                self._check_name(label, "Метка прогона")
                out_dir = self.out / label
            job_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
            folder = self._writable(self.out / ".jobs" / job_id)
            folder.mkdir(parents=True)
            command = [
                *self.job_launcher,
                *args,
                "--out",
                str(out_dir),
                "--events",
                str(folder / "events.jsonl"),
            ]
            with (folder / "job.log").open("wb") as log:
                process = subprocess.Popen(
                    command,
                    cwd=self.root,
                    env={**os.environ, "PYTHONUTF8": "1"},
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            job = _Job(
                job_id=job_id,
                folder=folder,
                out_dir=out_dir,
                kit=self._show(source),
                mode=mode,
                process=process,
                started=time.monotonic(),
                started_at=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            self._jobs[job_id] = job
        return {
            "job_id": job_id,
            "mode": mode,
            "kit": job.kit,
            "out": self._show(out_dir),
            "pages": pages,
            "started_at": job.started_at,
        }

    def audit_status(self, job_id: str | None = None) -> dict[str, Any]:
        """Сообщает состояние прогона: ход по стадиям, итог или причину сбоя.

        Args:
            job_id: Номер прогона; без него берётся последний прогон сеанса.

        Returns:
            Состояние `running`, `done`, `failed` или `cancelled`, стадии с временем,
            у готового прогона путь результата и число записей по спискам.

        Raises:
            ToolInputError: Прогона с таким номером нет.
        """
        job = self._job(job_id)
        events = _read_events(job.folder / "events.jsonl")
        final = next((e for e in reversed(events) if e.get("event") in ("done", "error")), None)
        code = job.process.poll()
        status: dict[str, Any] = {
            "job_id": job.job_id,
            "mode": job.mode,
            "kit": job.kit,
            "elapsed_seconds": round(time.monotonic() - job.started),
            "stages": _stages(events),
        }
        if job.cancelled:
            status["state"] = "cancelled"
        elif final is not None and final["event"] == "done":
            status["state"] = "done"
            status["run"] = self._show(job.out_dir / final["kit_id"])
            status["summary"] = {key: final[key] for key in (*LISTS, "skipped")}
        elif final is not None:
            status["state"] = "failed"
            status["error"] = final.get("message", "")
        elif code is None:
            status["state"] = "running"
            current = [stage for stage in status["stages"] if stage["seconds"] is None]
            status["current"] = current[-1]["label"] if current else None
        else:
            status["state"] = "failed"
            log = job.folder / "job.log"
            status["error"] = (
                f"Процесс прогона завершился с кодом {code} без итога. "
                f"Последние строки журнала {self._show(log)}:\n{_tail(log)}"
            )
        return status

    def cancel_audit(self, job_id: str | None = None) -> dict[str, Any]:
        """Останавливает идущий прогон; закончившийся прогон не меняется.

        Args:
            job_id: Номер прогона; без него берётся последний прогон сеанса.

        Returns:
            Состояние прогона после остановки.

        Raises:
            ToolInputError: Прогона с таким номером нет.
        """
        job = self._job(job_id)
        if job.process.poll() is None:
            job.cancelled = True
            _stop(job.process)
        return self.audit_status(job.job_id)

    def shutdown(self) -> None:
        """Останавливает прогоны сеанса: сервер выключается или тест закончился."""
        for job in self._jobs.values():
            if job.process.poll() is None:
                job.cancelled = True
                _stop(job.process)

    # --- Чтение результатов ---

    def list_runs(self) -> dict[str, Any]:
        """Перечисляет готовые прогоны в каталоге вывода, новые первыми.

        Returns:
            Путь, идентификатор комплекта, метка, время, модель и число записей каждого прогона.
        """
        dated: list[tuple[datetime, dict[str, Any]]] = []
        for folder in self._runs():
            report, _ = self._load(folder)
            dated.append(
                (
                    report.created_at,
                    {
                        "run": self._show(folder),
                        "kit_id": report.kit_id,
                        "label": folder.parent.name if folder.parent != self.out else None,
                        "created_at": report.created_at.isoformat(timespec="seconds"),
                        "model": report.model,
                        "counts": _counts(report),
                    },
                )
            )
        dated.sort(key=lambda pair: pair[0], reverse=True)
        return {"runs": [entry for _, entry in dated]}

    def report_summary(self, run: str) -> dict[str, Any]:
        """Сводка прогона: записи по спискам, проверкам и критичности, файлы и пропуски.

        Args:
            run: Путь папки прогона или идентификатор комплекта.

        Returns:
            Число записей по спискам, разбивка по проверкам и критичности,
            документы комплекта, пропущенные проверки с причинами, время стадий, файлы.

        Raises:
            ToolInputError: Прогона нет.
        """
        folder = self._run_folder(run)
        report, kit = self._load(folder)
        by_check: dict[str, Counter[str]] = {}
        by_severity: dict[str, Counter[str]] = {name: Counter() for name in LISTS[:2]}
        for record, list_name in _records(report):
            by_check.setdefault(record.check_id, Counter())[list_name] += 1
            if list_name != "silent":
                by_severity[list_name][record.severity or "none"] += 1
        documents = [
            {"doc_id": doc.doc_id, "file": Path(doc.path).name, "pages": len(doc.pages)}
            for doc in (kit.documents if kit else [])
        ]
        pages = folder / "pages"
        return {
            "run": self._show(folder),
            "kit_id": report.kit_id,
            "created_at": report.created_at.isoformat(timespec="seconds"),
            "model": report.model,
            "counts": _counts(report),
            "by_check": {key: dict(value) for key, value in sorted(by_check.items())},
            "by_severity": {key: dict(value) for key, value in by_severity.items()},
            "documents": documents,
            "skipped": [item.model_dump() for item in report.skipped],
            "timings": {stage: round(seconds, 1) for stage, seconds in report.timings.items()},
            "files": [
                self._show(path)
                for path in sorted(folder.iterdir())
                if path.is_file() and path.suffix in (".html", ".json", ".csv", ".jsonl")
            ],
            "page_images": len(list(pages.glob("*.png"))) if pages.is_dir() else 0,
        }

    def list_findings(
        self,
        run: str,
        bucket: str | None = None,
        check_id: str | None = None,
        severity: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Перечисляет записи прогона кратко: проверка, критичность, текст, файл и страница.

        Без `bucket` выводятся оба списка отчёта, записи режима silent только по запросу.

        Args:
            run: Путь папки прогона или идентификатор комплекта.
            bucket: `findings` («Замечания»), `manual` («Проверить вручную») или `silent`.
            check_id: Проверка: полный идентификатор (`B01_totals`) или код (`B01`).
            severity: `high`, `medium` или `low`.
            offset: Сколько записей пропустить.
            limit: Сколько записей вернуть, не больше 200.

        Returns:
            Общее число подходящих записей, страница записей и смещение следующей страницы.

        Raises:
            ToolInputError: Прогона нет, неизвестный список или критичность.
        """
        if bucket is not None and bucket not in LISTS:
            raise ToolInputError(f"Список {bucket}: допустимо {', '.join(LISTS)}.")
        severities = RULE_CHOICES["severity"]
        if severity is not None and severity not in severities:
            raise ToolInputError(f"Критичность {severity}: допустимо {', '.join(severities)}.")
        folder = self._run_folder(run)
        report, kit = self._load(folder)
        names = _file_names(kit)
        rows = []
        for record, list_name in _records(report):
            if bucket is None and list_name == "silent":
                continue
            if bucket is not None and list_name != bucket:
                continue
            if check_id is not None and check_id not in (record.check_id, _code(record)):
                continue
            if severity is not None and record.severity != severity:
                continue
            place = next((side.evidence for side in record.compared if side.evidence), None)
            rows.append(
                {
                    "id": record.id,
                    "check_id": record.check_id,
                    "list": list_name,
                    "severity": record.severity,
                    "confidence": record.confidence,
                    "message": record.message,
                    "file": names.get(place.doc_id, place.doc_id) if place else None,
                    "page": place.page if place else None,
                }
            )
        limit = max(1, min(limit, PAGE_LIMIT))
        offset = max(0, offset)
        page = rows[offset : offset + limit]
        following = offset + limit if offset + limit < len(rows) else None
        return {
            "run": self._show(folder),
            "total": len(rows),
            "offset": offset,
            "findings": page,
            "next_offset": following,
        }

    def get_finding(self, run: str, finding_id: str) -> dict[str, Any]:
        """Возвращает запись целиком: стороны сравнения с файлами и цитатами, норму, изображения.

        Args:
            run: Путь папки прогона или идентификатор комплекта.
            finding_id: Идентификатор записи из `list_findings`.

        Returns:
            Поля записи; у каждой стороны сравнения файл, страница, цитата и канал чтения.

        Raises:
            ToolInputError: Прогона или записи нет.
        """
        folder = self._run_folder(run)
        report, kit = self._load(folder)
        record, list_name = self._find(report, finding_id)
        names = _file_names(kit)
        compared = []
        for side in record.compared:
            evidence = side.evidence
            compared.append(
                {
                    "label": side.label,
                    "value": side.value,
                    "file": names.get(evidence.doc_id, evidence.doc_id) if evidence else None,
                    "doc_id": evidence.doc_id if evidence else None,
                    "page": evidence.page if evidence else None,
                    "quote": evidence.quote if evidence else None,
                    "channel": evidence.channel if evidence else None,
                    "entity_id": side.entity_id,
                }
            )
        images = finding_images(folder.parent, folder.name, record.id)
        return {
            "id": record.id,
            "check_id": record.check_id,
            "type": record.type,
            "list": list_name,
            "severity": record.severity,
            "confidence": record.confidence,
            "message": record.message,
            "recommendation": record.recommendation,
            "norm": record.norm.model_dump() if record.norm else None,
            "compared": compared,
            "images": [self._show(path) for path in images],
        }

    def finding_images(self, run: str, finding_id: str) -> list[Path]:
        """Находит изображения страниц с рамкой вокруг основания записи.

        Args:
            run: Путь папки прогона или идентификатор комплекта.
            finding_id: Идентификатор записи.

        Returns:
            Пути PNG по порядку сторон сравнения.

        Raises:
            ToolInputError: Прогона или записи нет, изображений нет.
        """
        folder = self._run_folder(run)
        report, _ = self._load(folder)
        record, _ = self._find(report, finding_id)
        images = finding_images(folder.parent, folder.name, record.id)
        if not images:
            raise ToolInputError(
                f"У записи {record.id} нет изображений страниц: их нет у прогона по kit.json "
                "без PDF и кеша разбора. Цитата и страница есть в get_finding."
            )
        return images

    def page_text(self, run: str, document: str, page: int) -> dict[str, Any]:
        """Возвращает текст страницы документа так, как его прочитала система.

        Args:
            run: Путь папки прогона или идентификатор комплекта.
            document: Имя файла (`invoice.pdf`) или `doc_id`.
            page: Номер страницы с 1.

        Returns:
            Строки страницы с номерами и каналом чтения (`text`, `ocr`) и текст
            на изображениях страницы.

        Raises:
            ToolInputError: Прогона, `kit.json`, документа или страницы нет;
                имя файла подходит к нескольким документам.
        """
        folder = self._run_folder(run)
        _, kit = self._load(folder)
        if kit is None:
            raise ToolInputError(f"В прогоне {run} нет kit.json: текст страниц не сохранён.")
        doc = _document(kit, document)
        found = next((item for item in doc.pages if item.number == page), None)
        if found is None:
            raise ToolInputError(
                f"В документе {Path(doc.path).name} страниц {len(doc.pages)}: страницы {page} нет."
            )
        return {
            "file": Path(doc.path).name,
            "doc_id": doc.doc_id,
            "page": page,
            "pages": len(doc.pages),
            "readable": found.readable,
            "has_text_layer": found.has_text_layer,
            "lines": [
                {"id": line.id, "text": line.text, "channel": line.channel} for line in found.lines
            ],
            "images": [
                {"id": image.id, "lines": [line.text for line in image.lines]}
                for image in found.images
            ],
        }

    # --- Проверки и настройки ---

    def list_checks(self, rules: str | None = None) -> dict[str, Any]:
        """Перечисляет проверки реестра с режимом, списком и критичностью из настроек.

        Args:
            rules: Файл настроек; без него `rules/rules.yaml`.

        Returns:
            Проверки по идентификатору: тип, что сверяет, нужные данные, режим,
            список, критичность и рекомендация.

        Raises:
            ToolInputError: Файла настроек нет или он не проходит схему.
        """
        path = RULES_DIR / "rules.yaml" if rules is None else self._path(rules)
        settings = self._rules(path)
        checks = []
        for check_id, spec in sorted(REGISTRY.items()):
            config = settings.checks.get(check_id, RuleConfig())
            doc = sys.modules[spec.func.__module__].__doc__ or ""
            checks.append(
                {
                    "id": check_id,
                    "type": spec.type,
                    "summary": doc.strip().splitlines()[0] if doc.strip() else check_id,
                    "needs": list(spec.needs),
                    "optional": list(spec.optional),
                    "mode": config.mode,
                    "bucket": config.bucket,
                    "severity": config.severity,
                    "recommendation": config.recommendation,
                }
            )
        return {"rules": self._show(path), "checks": checks}

    def make_rules(
        self, name: str, changes: dict[str, dict[str, str]], base: str | None = None
    ) -> dict[str, Any]:
        """Пишет копию настроек с правками режима, списка и критичности в `<out>/rules/<имя>.yaml`.

        Исходный файл не меняется. Копию читает `start_audit` через параметр `rules`.

        Args:
            name: Имя копии без расширения.
            changes: Правки по идентификатору проверки, например
                `{"G01_image_dates": {"bucket": "findings"}}`. Поля: `mode`, `bucket`, `severity`.
            base: Исходный файл; без него `rules/rules.yaml`.

        Returns:
            Путь копии и список применённых правок.

        Raises:
            ToolInputError: Неизвестная проверка, поле или значение; исходного файла нет.
        """
        self._check_name(name, "Имя файла настроек")
        if not changes:
            raise ToolInputError("Правок нет: назовите проверку и поле, например G01_image_dates.")
        applied = []
        for check_id, fields in changes.items():
            if check_id not in REGISTRY:
                raise ToolInputError(
                    f"Проверки {check_id} нет в реестре: list_checks перечисляет проверки."
                )
            for field, value in fields.items():
                choices = RULE_CHOICES.get(field)
                if choices is None:
                    raise ToolInputError(f"Поле {field}: менять можно mode, bucket, severity.")
                if value not in choices:
                    allowed = ", ".join(choices)
                    raise ToolInputError(
                        f"Поле {field} проверки {check_id}: {value!r}, допустимо {allowed}."
                    )
                applied.append(f"{check_id}.{field} = {value}")
        source = RULES_DIR / "rules.yaml" if base is None else self._path(base)
        self._rules(source)
        data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        checks = data.setdefault("checks", {})
        for check_id, fields in changes.items():
            checks.setdefault(check_id, {}).update(fields)
        target = self._writable(self.out / "rules" / f"{name}.yaml")
        target.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# Копия {self._show(source)} для пробного прогона. Правки: {'; '.join(applied)}\n"
        )
        body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        target.write_text(header + body, encoding="utf-8")
        self._rules(target)
        return {"path": self._show(target), "base": self._show(source), "changes": applied}

    # --- Внутреннее ---

    def _path(self, raw: str) -> Path:
        """Переводит путь от агента в абсолютный внутри проекта или каталога вывода.

        Args:
            raw: Путь от корня проекта или абсолютный.

        Returns:
            Абсолютный путь.

        Raises:
            ToolInputError: Путь выводит за пределы проекта и каталога вывода.
        """
        path = Path(raw).expanduser()
        path = (path if path.is_absolute() else self.root / path).resolve()
        if not (path.is_relative_to(self.root) or path.is_relative_to(self.out)):
            raise ToolInputError(
                f"Путь {raw} лежит за пределами проекта {self.root.as_posix()}: "
                "инструменты читают только папки проекта и каталог вывода."
            )
        return path

    def _writable(self, path: Path) -> Path:
        """Проверяет, что запись идёт внутрь каталога вывода.

        Args:
            path: Путь, куда инструмент собирается писать.

        Returns:
            Тот же путь.

        Raises:
            ToolInputError: Путь вне каталога вывода.
        """
        if not path.resolve().is_relative_to(self.out):
            raise ToolInputError(f"Запись за пределами каталога вывода запрещена: {path}.")
        return path

    def _check_name(self, name: str, what: str) -> None:
        """Проверяет имя комплекта, метки или файла: без папок и пробелов.

        Args:
            name: Имя от агента.
            what: Что называется, для текста ошибки.

        Raises:
            ToolInputError: Имя не подходит.
        """
        if not _NAME.fullmatch(name) or name in (".", ".."):
            raise ToolInputError(
                f"{what} {name!r}: допустимы буквы, цифры, «_», «-» и «.», без папок и пробелов."
            )

    def _show(self, path: Path) -> str:
        """Записывает путь для агента: от корня проекта, если путь внутри него.

        Args:
            path: Абсолютный путь.

        Returns:
            Путь от корня проекта или абсолютный путь.
        """
        resolved = path.resolve()
        if resolved.is_relative_to(self.root):
            return resolved.relative_to(self.root).as_posix()
        return resolved.as_posix()

    def _running_job(self) -> _Job | None:
        """Находит прогон, процесс которого ещё идёт.

        Returns:
            Идущий прогон или `None`.
        """
        return next((job for job in self._jobs.values() if job.process.poll() is None), None)

    def _job(self, job_id: str | None) -> _Job:
        """Находит прогон сеанса по номеру; без номера берёт последний.

        Args:
            job_id: Номер прогона или `None`.

        Returns:
            Прогон.

        Raises:
            ToolInputError: Прогонов не было или номера нет.
        """
        if job_id is None:
            if not self._jobs:
                raise ToolInputError("В этом сеансе прогонов не было: list_runs покажет готовые.")
            return list(self._jobs.values())[-1]
        job = self._jobs.get(job_id)
        if job is None:
            raise ToolInputError(
                f"Прогона {job_id} в этом сеансе нет. Готовые прогоны показывает list_runs, "
                f"журнал прошлых сеансов лежит в {self._show(self.out / '.jobs')}."
            )
        return job

    def _runs(self) -> list[Path]:
        """Находит папки готовых прогонов: в них есть `findings.json`.

        Returns:
            Папки прогонов `<out>/<kit_id>/` и `<out>/<метка>/<kit_id>/`.
        """
        found = [*self.out.glob("*/findings.json"), *self.out.glob("*/*/findings.json")]
        return sorted({path.parent for path in found if ".jobs" not in path.parts})

    def _run_folder(self, run: str) -> Path:
        """Находит папку прогона по пути или идентификатору комплекта.

        Args:
            run: Путь папки прогона или идентификатор комплекта.

        Returns:
            Папка прогона с `findings.json`.

        Raises:
            ToolInputError: Прогона нет или идентификатор подходит к нескольким прогонам.
        """
        if "/" not in run and "\\" not in run and not (self.root / run).exists():
            matches = [folder for folder in self._runs() if folder.name == run]
            if not matches:
                raise ToolInputError(f"Прогон {run} не найден: list_runs перечисляет готовые.")
            if len(matches) > 1:
                paths = ", ".join(self._show(folder) for folder in matches)
                raise ToolInputError(f"Прогонов комплекта {run} несколько: {paths}. Назовите путь.")
            return matches[0]
        folder = self._path(run)
        if not (folder / "findings.json").is_file():
            raise ToolInputError(f"Прогон {run} не найден: в папке нет findings.json.")
        return folder

    def _load(self, folder: Path) -> tuple[Report, Kit | None]:
        """Читает отчёт и комплект прогона; повторное чтение берёт их из памяти.

        Args:
            folder: Папка прогона.

        Returns:
            Отчёт и комплект; комплекта нет, если нет `kit.json`.
        """
        report_path, kit_path = folder / "findings.json", folder / "kit.json"
        stamp = (
            report_path.stat().st_mtime_ns,
            kit_path.stat().st_mtime_ns if kit_path.is_file() else 0,
        )
        cached = self._cache.get(folder)
        if cached is not None and cached[0] == stamp:
            return cached[1], cached[2]
        report = Report.model_validate_json(report_path.read_text(encoding="utf-8"))
        kit = (
            Kit.model_validate_json(kit_path.read_text(encoding="utf-8"))
            if kit_path.is_file()
            else None
        )
        self._cache[folder] = (stamp, report, kit)
        return report, kit

    def _find(self, report: Report, finding_id: str) -> tuple[Finding, str]:
        """Находит запись прогона по идентификатору.

        Args:
            report: Отчёт прогона.
            finding_id: Идентификатор записи.

        Returns:
            Запись и её список.

        Raises:
            ToolInputError: Записи нет.
        """
        for record, list_name in _records(report):
            if record.id == finding_id:
                return record, list_name
        raise ToolInputError(
            f"Записи {finding_id} в прогоне нет: list_findings показывает идентификаторы."
        )

    def _rules(self, path: Path) -> Rules:
        """Читает файл настроек и переводит ошибки чтения в текст для агента.

        Args:
            path: Файл настроек.

        Returns:
            Настройки прогона.

        Raises:
            ToolInputError: Файла нет или он не проходит схему.
        """
        try:
            return load_rules(path)
        except FileNotFoundError as error:
            raise ToolInputError(str(error)) from error
        except ValueError as error:
            raise ToolInputError(
                f"Файл настроек {self._show(path)} не читается: {error}"
            ) from error


def server_location(url: str) -> str:
    """Определяет по адресу, где работает сервер модели.

    Адрес из частной сети или VPN (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
    `100.64.0.0/10`) в интернет не выходит: это сервер компании в корпоративном
    контуре, например LiteLLM или vLLM. Имя хоста без известного облачного адреса
    по одной строке не определить.

    Args:
        url: Значение `LLM_BASE_URL`.

    Returns:
        `local` для этой машины, `private_network` для сети компании или VPN,
        `external` для облачного сервера, `unknown`, если по адресу не определить.
    """
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return "unknown"
    if host in LOCAL_HOSTS:
        return "local"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        cloud = any(host == name or host.endswith(f".{name}") for name in CLOUD_HOSTS)
        return "external" if cloud else "unknown"
    if address.is_loopback:
        return "local"
    return "external" if address.is_global else "private_network"


def _setting_warnings(url: str, provider_pinned: bool) -> list[str]:
    """Называет настройки сервера модели, с которыми прогон не пройдёт.

    Args:
        url: Значение `LLM_BASE_URL`.
        provider_pinned: Задан ли `LLM_PROVIDER`.

    Returns:
        Тексты предупреждений; пусто, если настройки согласованы.
    """
    warnings = []
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        warnings.append(
            "LLM_BASE_URL пуст: запросы уйдут на сервер OpenAI по умолчанию. "
            "Впиши адрес сервера модели в .env."
        )
    elif provider_pinned and not (host == "openrouter.ai" or host.endswith(".openrouter.ai")):
        warnings.append(
            "LLM_PROVIDER задан, а сервер модели не OpenRouter: закрепление провайдера "
            "понимает только OpenRouter. Для сервера компании или локального сервера "
            "оставь LLM_PROVIDER пустым."
        )
    return warnings


def _is_pdf(path: Path) -> bool:
    """Отвечает, PDF ли это файл.

    Args:
        path: Путь.

    Returns:
        Истина для файла с расширением `.pdf` в любом регистре.
    """
    return path.is_file() and path.suffix.lower() == ".pdf"


def _pdfs(folder: Path) -> list[Path]:
    """Находит PDF в папке и вложенных папках, служебные папки `.jobs` пропускает.

    Args:
        folder: Папка поиска.

    Returns:
        PDF по порядку путей.
    """
    return sorted(path for path in folder.rglob("*") if _is_pdf(path) and ".jobs" not in path.parts)


def _page_count(pdfs: list[Path]) -> int | None:
    """Считает страницы PDF; для оценки времени прогона.

    Args:
        pdfs: Файлы PDF.

    Returns:
        Сумма страниц или `None`, если какой-то файл не открывается.
    """
    total = 0
    for path in pdfs:
        try:
            with pymupdf.open(path) as doc:
                total += doc.page_count
        except (RuntimeError, ValueError):
            return None
    return total


def _records(report: Report) -> list[tuple[Finding, str]]:
    """Перечисляет записи отчёта со списком каждой: оба списка отчёта, затем silent.

    Args:
        report: Отчёт прогона.

    Returns:
        Пары «запись, список».
    """
    pairs = [(record, record.bucket or "manual") for record in report.findings]
    return pairs + [(record, "silent") for record in report.silent]


def _counts(report: Report) -> dict[str, int]:
    """Считает записи прогона по спискам и пропущенные проверки.

    Args:
        report: Отчёт прогона.

    Returns:
        Число записей в `findings`, `manual`, `silent` и пропущенных проверок.
    """
    counted = Counter(list_name for _, list_name in _records(report))
    return {name: counted[name] for name in LISTS} | {"skipped": len(report.skipped)}


def _code(record: Finding) -> str:
    """Возвращает код проверки без пояснения: `B01` для `B01_totals`.

    Args:
        record: Запись прогона.

    Returns:
        Код проверки.
    """
    return record.check_id.split("_", 1)[0]


def _file_names(kit: Kit | None) -> dict[str, str]:
    """Сопоставляет `doc_id` и имя файла документа.

    Args:
        kit: Комплект прогона или `None`.

    Returns:
        Имя файла по `doc_id`; пусто без комплекта.
    """
    return {doc.doc_id: Path(doc.path).name for doc in kit.documents} if kit else {}


def _document(kit: Kit, document: str) -> ParsedDocument:
    """Находит документ комплекта по `doc_id`, имени файла или пути.

    Args:
        kit: Комплект прогона.
        document: `doc_id`, имя файла или путь.

    Returns:
        Документ.

    Raises:
        ToolInputError: Документа нет или имя подходит к нескольким документам.
    """
    found = [
        doc
        for doc in kit.documents
        if document in (doc.doc_id, Path(doc.path).name, Path(doc.path).as_posix())
    ]
    if not found:
        names = ", ".join(Path(doc.path).name for doc in kit.documents)
        raise ToolInputError(f"Документа {document} в комплекте нет. Документы: {names}.")
    if len(found) > 1:
        ids = ", ".join(f"{doc.doc_id} ({Path(doc.path).as_posix()})" for doc in found)
        raise ToolInputError(
            f"Имя {document} подходит к нескольким документам: {ids}. Назовите doc_id."
        )
    return found[0]


def _read_events(path: Path) -> list[dict[str, Any]]:
    """Читает события прогона; недописанную последнюю строку пропускает.

    Args:
        path: Файл `events.jsonl`.

    Returns:
        События по порядку.
    """
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _stages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Собирает стадии прогона из событий начала и конца.

    Args:
        events: События прогона.

    Returns:
        Стадии по порядку начала; у идущей стадии время `None`.
    """
    stages: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("event") != "stage":
            continue
        name = event["stage"]
        entry = stages.setdefault(
            name, {"stage": name, "label": STAGE_LABELS.get(name, name), "seconds": None}
        )
        if event.get("kind") == "end":
            entry["seconds"] = round(event.get("seconds") or 0.0, 1)
    return list(stages.values())


def _tail(path: Path) -> str:
    """Возвращает последние строки журнала процесса прогона.

    Args:
        path: Файл журнала.

    Returns:
        До `LOG_TAIL` последних строк или пустая строка.
    """
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-LOG_TAIL:])


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Останавливает процесс прогона вместе с его дочерними процессами.

    Args:
        process: Процесс прогона, запущенный в своей группе.
    """
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=10)
    except ProcessLookupError:
        return
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
