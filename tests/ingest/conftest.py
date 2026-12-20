"""Общие фикстуры тестов разбора PDF (задачи 3.1 и 3.2).

PDF собираются прямо в тестах (`tests/ingest/pdfs.py`): двоичных фикстур в git нет.
Настоящий PaddleOCR в тестах не запускается: его модели качаются из сети,
поэтому движок OCR всегда подменён записанными ответами (`FakeEngine`).
"""

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from auditor.ingest import ocr
from tests.ingest.pdfs import FakeEngine


@pytest.fixture(autouse=True)
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Отдельный каталог кеша на каждый тест: разбор не видит кеш соседних тестов."""
    path = tmp_path / "cache"
    monkeypatch.setenv("CACHE_DIR", str(path))
    return path


@pytest.fixture(autouse=True)
def ocr_engine(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    """Подменяет движок OCR; без заданного ответа он ничего не распознаёт."""
    engine = FakeEngine()
    monkeypatch.setattr(ocr, "engine", lambda: engine)
    return engine


@pytest.fixture
def save_pdf(tmp_path: Path) -> Callable[[pymupdf.Document, str], Path]:
    """Сохраняет собранный документ в `tmp_path` и возвращает путь к файлу."""

    def _save(doc: pymupdf.Document, name: str = "doc.pdf") -> Path:
        path = tmp_path / name
        doc.save(path)
        return path

    return _save
