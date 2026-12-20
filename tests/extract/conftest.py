"""Изоляция разбора синтетических PDF от загрузки моделей PaddleOCR."""

import pytest

from auditor.ingest import ocr
from tests.ingest.pdfs import FakeEngine


@pytest.fixture(autouse=True)
def ocr_engine(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    """Даёт тестам извлечения такой же движок с записанными ответами, как в tests/ingest."""
    engine = FakeEngine()
    monkeypatch.setattr(ocr, "engine", lambda: engine)
    return engine
