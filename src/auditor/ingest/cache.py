"""Кеш разбора на диске.

Каталог записи: `CACHE_DIR/ingest/<ключ>/`, в нём `document.json`
(`ParsedDocument` целиком) и PNG страниц. Ключ строится из sha256 файла,
версии модуля и параметров разбора (раздел 4 `docs/architecture.md`):
после смены любого из них старая запись не подставляется.

Запись идёт во временный каталог рядом и переименовывается в конце, поэтому
прерванный разбор не оставляет полузаписанный кеш.
"""

import hashlib
import json
import os
import shutil
from pathlib import Path

from pydantic import ValidationError

from auditor.config import load_settings
from auditor.ingest import params
from auditor.models import ParsedDocument

DOCUMENT_FILE = "document.json"
"""Имя файла с разобранным документом в каталоге записи."""


def cache_root() -> Path:
    """Каталог кеша разбора из настройки `CACHE_DIR`, абсолютный путь.

    Returns:
        `CACHE_DIR/ingest`; каталог может ещё не существовать.
    """
    return (load_settings().cache_dir / "ingest").resolve()


def entry_dir(sha256: str) -> Path:
    """Каталог записи кеша для файла с данным хешем при текущих параметрах.

    Args:
        sha256: Полный sha256 файла в шестнадцатеричном виде.

    Returns:
        Путь к каталогу записи; имя состоит из первых 16 знаков ключа.
    """
    payload = json.dumps(
        {"sha256": sha256, "version": params.INGEST_VERSION, "params": params.cache_params()},
        sort_keys=True,
    )
    return cache_root() / hashlib.sha256(payload.encode()).hexdigest()[:16]


def load(directory: Path) -> ParsedDocument | None:
    """Читает запись кеша, если она целая.

    Args:
        directory: Каталог записи из `entry_dir`.

    Returns:
        Разобранный документ; `None`, если записи нет, файл не читается
        или пропал PNG страницы либо вырезка изображения.
    """
    path = directory / DOCUMENT_FILE
    if not path.is_file():
        return None
    try:
        doc = ParsedDocument.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, OSError):
        return None
    files = [page.render_path for page in doc.pages]
    files += [image.path for page in doc.pages for image in page.images]
    if not all(path.is_file() for path in files):
        return None
    return doc


def staging_dir(directory: Path) -> Path:
    """Создаёт пустой временный каталог рядом с каталогом записи.

    Args:
        directory: Каталог записи из `entry_dir`.

    Returns:
        Путь к временному каталогу, в который пишутся PNG и документ.
    """
    staging = directory.with_name(f"{directory.name}.tmp-{os.getpid()}")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    return staging


def discard(staging: Path) -> None:
    """Удаляет временный каталог прерванного разбора.

    Args:
        staging: Временный каталог из `staging_dir`; отсутствующий пропускается.
    """
    shutil.rmtree(staging, ignore_errors=True)


def store(doc: ParsedDocument, staging: Path, directory: Path) -> None:
    """Записывает документ во временный каталог и переносит его на место записи.

    Пути PNG в `doc` уже должны указывать в `directory`: сами файлы лежат
    в `staging` и переезжают вместе с ним. Старая запись с тем же ключом
    (например, без PNG) удаляется.

    Args:
        doc: Разобранный документ.
        staging: Временный каталог из `staging_dir` с PNG страниц.
        directory: Каталог записи из `entry_dir`.
    """
    (staging / DOCUMENT_FILE).write_text(doc.model_dump_json(), encoding="utf-8")
    shutil.rmtree(directory, ignore_errors=True)
    staging.rename(directory)
