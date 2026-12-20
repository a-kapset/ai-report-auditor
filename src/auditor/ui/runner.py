"""Логика оболочки без Streamlit: загрузка комплекта, запуск конвейера, файлы результата.

Оболочка (`app.py`) только рисует страницу и вызывает эти функции, поэтому
их можно проверить тестами без браузера.

Загруженные файлы пишутся только внутрь папки комплекта: путь из имени файла
или из архива не может выйти за её пределы. Ход по стадиям оболочка узнаёт
из журнала `auditor.pipeline`: конвейер пишет туда начало и конец каждой стадии.
"""

import io
import logging
import re
import zipfile
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from auditor import pipeline
from auditor.models import Kit, Report

STAGE_LABELS = {
    "ingest": "Разбор PDF",
    "classify": "Классификация страниц",
    "extract": "Извлечение данных",
    "match": "Сопоставление",
    "checks": "Проверки",
    "report": "Отчёт",
}
"""Подписи стадий конвейера для проверяющего."""

RESULT_FILES = ("report.html", "extracted.html", "findings.csv", "findings.json", "kit.json")
"""Файлы результата в порядке, в котором оболочка их предлагает."""


@dataclass(frozen=True)
class StageEvent:
    """Начало или конец стадии; у конца есть время в секундах."""

    stage: str
    kind: Literal["start", "end"]
    seconds: float | None = None


def save_uploads(files: Iterable[tuple[str, bytes]], target: Path) -> Path:
    """Сохраняет загруженные файлы комплекта и распаковывает архивы.

    Имя файла может содержать папки, как при загрузке папки целиком.
    Части пути «..» и начальная косая черта отбрасываются, поэтому файл
    остаётся внутри `target`. Архив ZIP распаковывается в `target`.

    Args:
        files: Пары «имя файла, содержимое».
        target: Папка комплекта; создаётся, если её нет.

    Returns:
        Папка комплекта.
    """
    target.mkdir(parents=True, exist_ok=True)
    for name, data in files:
        if name.lower().endswith(".zip"):
            extract_zip(data, target)
            continue
        path = _inside(target, name)
        if path is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return target


def extract_zip(data: bytes, target: Path) -> None:
    """Распаковывает архив комплекта.

    Записи с абсолютным путём или с «..» в пути пропускаются целиком:
    такой архив пытается писать за пределы папки.

    Args:
        data: Содержимое архива ZIP.
        target: Папка, куда распаковать; создаётся, если её нет.
    """
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            path = PurePosixPath(info.filename.replace("\\", "/"))
            if info.is_dir() or path.is_absolute() or ".." in path.parts:
                continue
            destination = target.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(info))


def run_audit(
    *,
    kit_dir: Path | None = None,
    kit_json: Path | None = None,
    out_dir: Path,
    rules_path: Path | None = None,
    on_stage: Callable[[StageEvent], None] | None = None,
) -> Report:
    """Запускает конвейер и сообщает о начале и конце каждой стадии.

    Args:
        kit_dir: Папка комплекта для полного прогона.
        kit_json: Готовый `kit.json` вместо папки.
        out_dir: Каталог вывода; результат ляжет в `<out_dir>/<kit_id>/`.
        rules_path: Файл настроек; `None` означает `rules/rules.yaml`.
        on_stage: Вызывается на начале и конце стадии.

    Returns:
        Отчёт прогона.

    Raises:
        pipeline.PipelineError: Прогон нельзя выполнить; текст ошибки понятен без кода.
    """
    with _stage_events(on_stage):
        return pipeline.run(kit_dir, out_dir, rules_path=rules_path, kit_json=kit_json)


def load_result(out_dir: Path, kit_id: str) -> tuple[Report, Kit]:
    """Читает результат прогона из папки комплекта.

    Args:
        out_dir: Каталог вывода.
        kit_id: Идентификатор комплекта.

    Returns:
        Отчёт из `findings.json` и комплект из `kit.json`.
    """
    folder = out_dir / kit_id
    report = Report.model_validate_json((folder / "findings.json").read_text(encoding="utf-8"))
    kit = Kit.model_validate_json((folder / "kit.json").read_text(encoding="utf-8"))
    return report, kit


def result_files(out_dir: Path, kit_id: str) -> list[Path]:
    """Перечисляет файлы результата, которые есть в папке комплекта.

    Args:
        out_dir: Каталог вывода.
        kit_id: Идентификатор комплекта.

    Returns:
        Пути в порядке `RESULT_FILES`; файлов, которых нет, в списке нет.
    """
    folder = out_dir / kit_id
    return [folder / name for name in RESULT_FILES if (folder / name).is_file()]


def finding_images(out_dir: Path, kit_id: str, finding_id: str) -> list[Path]:
    """Находит изображения страниц с рамками для одного замечания.

    Имя файла начинается с идентификатора замечания, в котором знаки кроме
    латиницы, цифр, «_» и «-» заменены на «_»: так его пишет `report/pages.py`.

    Args:
        out_dir: Каталог вывода.
        kit_id: Идентификатор комплекта.
        finding_id: Идентификатор замечания.

    Returns:
        Пути изображений по имени; пустой список, если их нет.
    """
    prefix = re.sub(r"[^A-Za-z0-9_-]", "_", finding_id) or "finding"
    return sorted((out_dir / kit_id / "pages").glob(f"{prefix}-*.png"))


def _inside(root: Path, name: str) -> Path | None:
    """Строит путь файла внутри папки, отбрасывая части, которые выводят наружу.

    Args:
        root: Папка комплекта.
        name: Имя файла, возможно с папками.

    Returns:
        Путь внутри `root` или `None`, если от имени ничего не осталось.
    """
    parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in ("/", ".", "..")]
    return root.joinpath(*parts) if parts else None


class _StageHandler(logging.Handler):
    """Передаёт записи конвейера о стадиях в функцию оболочки."""

    def __init__(self, callback: Callable[[StageEvent], None]) -> None:
        super().__init__(logging.INFO)
        self._callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        """Вызывает функцию оболочки для записи о начале или конце стадии.

        Args:
            record: Запись журнала `auditor.pipeline`.
        """
        stage = getattr(record, "stage", None)
        kind = getattr(record, "stage_event", None)
        if stage and kind in ("start", "end"):
            self._callback(StageEvent(stage, kind, getattr(record, "seconds", None)))


@contextmanager
def _stage_events(callback: Callable[[StageEvent], None] | None) -> Generator[None]:
    """Подписывает функцию оболочки на записи конвейера о стадиях на время прогона.

    Args:
        callback: Функция оболочки или `None`, если ход по стадиям не нужен.
    """
    if callback is None:
        yield
        return
    logger = logging.getLogger("auditor.pipeline")
    handler = _StageHandler(callback)
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
