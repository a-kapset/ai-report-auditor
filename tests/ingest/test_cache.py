"""Кеш разбора (задача 3.1).

По разделу 4 `docs/architecture.md` ключ кеша состоит из хеша файла, версии
модуля разбора и параметров разбора: после смены параметров старый результат
не подставляется. Тесты смотрят на результат разбора: правка, внесённая
в файл кеша, видна при повторном разборе, только если кеш действительно
использован.
"""

import json
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from auditor import ingest
from tests.ingest.pdfs import new_page, put

SavePdf = Callable[[pymupdf.Document, str], Path]

ORIGINAL = "Исходный текст"
TAMPERED = "Текст из кеша"


@pytest.fixture
def pdf(save_pdf: SavePdf) -> Path:
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, ORIGINAL)
    return save_pdf(doc, "cached.pdf")


def _tamper_cache(cache_dir: Path) -> None:
    """Подменяет текст первой строки во всех сохранённых документах кеша."""
    files = list(cache_dir.rglob("document.json"))
    assert files, "разбор не записал document.json в каталог кеша"
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["pages"][0]["lines"][0]["text"] = TAMPERED
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _first_line(path: Path) -> str:
    return ingest.parse(path).pages[0].lines[0].text


def test_reparse_taken_from_cache(pdf: Path, cache_dir: Path) -> None:
    """Повторный разбор берётся из кеша."""
    assert _first_line(pdf) == ORIGINAL
    _tamper_cache(cache_dir)

    assert _first_line(pdf) == TAMPERED


def test_cache_lives_in_cache_dir_setting_folder(pdf: Path, cache_dir: Path) -> None:
    """Кеш лежит в каталоге из настройки cache_dir."""
    parsed = ingest.parse(pdf)

    assert parsed.pages[0].render_path.is_relative_to(cache_dir.resolve())


def test_after_parameter_change_reparsed(
    pdf: Path, cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После смены параметра документ разбирается заново."""
    ingest.parse(pdf)
    _tamper_cache(cache_dir)
    monkeypatch.setattr("auditor.ingest.params.RENDER_DPI", 100)

    parsed = ingest.parse(pdf)

    assert parsed.pages[0].lines[0].text == ORIGINAL
    assert parsed.pages[0].render_dpi == 100


def test_after_module_version_change_reparsed(
    pdf: Path, cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После смены версии модуля документ разбирается заново."""
    ingest.parse(pdf)
    _tamper_cache(cache_dir)
    monkeypatch.setattr("auditor.ingest.params.INGEST_VERSION", "test-next")

    assert _first_line(pdf) == ORIGINAL


def test_missing_png_triggers_reparse(pdf: Path, cache_dir: Path) -> None:
    """Пропавший PNG вызывает повторный разбор."""
    first = ingest.parse(pdf)
    _tamper_cache(cache_dir)
    first.pages[0].render_path.unlink()

    parsed = ingest.parse(pdf)

    assert parsed.pages[0].lines[0].text == ORIGINAL
    assert parsed.pages[0].render_path.is_file()


def test_password_protected_pdf_leaves_no_temp_dir(save_pdf: SavePdf, cache_dir: Path) -> None:
    """Запароленный PDF не оставляет временного каталога."""
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, ORIGINAL)
    path = save_pdf(doc, "plain.pdf")
    locked = path.with_name("locked.pdf")
    pymupdf.open(path).save(
        locked, encryption=pymupdf.mupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user"
    )

    with pytest.raises(ValueError, match="паролем"):
        ingest.parse(locked)

    leftovers = list(cache_dir.rglob("*")) if cache_dir.exists() else []
    assert leftovers == []


def test_changed_file_reparsed(save_pdf: SavePdf, cache_dir: Path) -> None:
    """Изменённый файл разбирается заново."""
    doc = pymupdf.open()
    put(new_page(doc), 20, 40, ORIGINAL)
    path = save_pdf(doc, "changing.pdf")
    ingest.parse(path)

    doc = pymupdf.open()
    put(new_page(doc), 20, 40, "Новая редакция")
    save_pdf(doc, "changing.pdf")

    assert _first_line(path) == "Новая редакция"
