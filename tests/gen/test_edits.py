from collections import Counter
from pathlib import Path

import pymupdf
import pytest
import yaml

PDFS = ("contract.pdf", "act.pdf", "invoice.pdf", "content_report.pdf", "fin_report.pdf")
DOC_FILES = {
    "акт": "act.pdf",
    "счёт": "invoice.pdf",
    "со": "content_report.pdf",
    "фо": "fin_report.pdf",
}
FIELDS = {"id", "kit", "doc", "page", "type", "channel", "basis", "text", "core", "check_id"}

# Какой файл меняет каждая правка; остальные файлы комплекта совпадают с чистым.
CHANGED = {
    "mini_invoice_sum": {"invoice.pdf"},
    "mini_act_qty": {"act.pdf"},
    "mini_fin_month": {"fin_report.pdf"},
    "mini_no_payment": {"fin_report.pdf"},
    "mini_photo_dup": {"content_report.pdf"},
    "mini_photo_swap": {"content_report.pdf"},
    "mini_no_invoice": {"invoice.pdf"},
}


def gold(kit_dir: Path) -> list[dict]:
    return yaml.safe_load((kit_dir / "gold.yaml").read_text(encoding="utf-8"))


def pdf_text(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return "\n".join(page.get_text() for page in doc)


def page_with(path: Path, marker: str) -> int:
    with pymupdf.open(path) as doc:
        for page in doc:
            if marker in " ".join(page.get_text().split()):
                return page.number + 1
    raise AssertionError(f"{marker!r} не найдено в {path.name}")


def keys(records: list[dict]) -> Counter:
    return Counter((record["check_id"], record["doc"], record["page"]) for record in records)


# --- Набор комплектов и формат эталона ---


def test_at_least_five_error_kits(built):
    """Комплектов с ошибками не меньше пяти."""
    assert sum(1 for path in built.values() if gold(path)) >= 5


def test_catalog_contains_all_edits(built):
    """Каталог содержит все правки."""
    assert set(CHANGED) | {"mini_clean"} <= set(built)


@pytest.mark.parametrize("kit", sorted(CHANGED))
def test_edit_changes_only_its_document(built, kit):
    """Правка меняет только свой документ."""
    clean = built["mini_clean"]
    for name in PDFS:
        edited = built[kit] / name
        if name in CHANGED[kit]:
            assert not edited.exists() or edited.read_bytes() != (clean / name).read_bytes(), name
        else:
            assert edited.read_bytes() == (clean / name).read_bytes(), name


def test_gold_entries_in_2_1_format(built):
    """Записи эталона в формате 2.1."""
    for kit, path in built.items():
        for record in gold(path):
            assert set(record) == FIELDS, record
            assert record["kit"] == kit
            assert record["doc"] in DOC_FILES
            assert isinstance(record["core"], bool)
            assert record["type"] in set("ABCDEFGHIJ")
            assert record["check_id"] is None or record["check_id"][0] == record["type"]
            assert record["text"]


def test_gold_entry_page_exists_in_document(built):
    """Страница записи эталона есть в документе."""
    for path in built.values():
        for record in gold(path):
            with pymupdf.open(path / DOC_FILES[record["doc"]]) as doc:
                assert 1 <= record["page"] <= doc.page_count, record


def test_gold_entry_ids_are_unique(built):
    """Идентификаторы записей эталона уникальны."""
    ids = [record["id"] for path in built.values() for record in gold(path)]
    assert len(ids) == len(set(ids))


# --- Отдельные правки ---


def test_amount_replacement_in_invoice(built):
    """Замена суммы в счёте применена."""
    kit = built["mini_invoice_sum"]

    # 122 500 − 4 × 7 500 + 4 × 8 750 = 127 500.
    assert "127 500,00" in pdf_text(kit / "invoice.pdf")
    assert keys(gold(kit)) == {("B01", "счёт", 1): 1}


def test_quantity_replacement_in_act(built):
    """Замена количества в акте применена."""
    kit = built["mini_act_qty"]
    with pymupdf.open(kit / "act.pdf") as doc:
        rows = doc[0].find_tables().tables[0].extract()

    # Строка 2: 10 × 2 500 = 25 000; итог 122 500 − 30 000 + 25 000 = 117 500.
    assert rows[2][5] == "10"
    assert rows[2][7] == "25 000,00"
    assert rows[-1][7] == "117 500,00"
    assert keys(gold(kit)) == {("B02", "акт", 1): 2, ("B01", "акт", 1): 1}


def test_month_substitution_in_fin_report(built):
    """Подмена месяца в ФО применена."""
    kit = built["mini_fin_month"]

    assert "с 01.09.2026 по 30.09.2026" in pdf_text(kit / "fin_report.pdf")
    assert "с 01.10.2026 по 31.10.2026" in pdf_text(kit / "act.pdf")
    assert keys(gold(kit)) == {("C01", "фо", 1): 1}


def test_deleted_payment_order_still_in_fin_table(built):
    """Удалённое платёжное поручение осталось в таблице ФО."""
    kit = built["mini_no_payment"]
    path = kit / "fin_report.pdf"

    with pymupdf.open(path) as doc:
        assert doc.page_count == 2
        headings = " ".join(page.get_text() for page in doc)
    assert "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 102" not in headings
    assert page_with(path, "п/п № 102 от 16.10.2026") == 1
    assert keys(gold(kit)) == {("B04", "фо", 1): 1}


def test_duplicated_photo_matches_first(built):
    """Дублированное фото совпадает с первым."""
    kit = built["mini_photo_dup"]
    path = kit / "content_report.pdf"

    with pymupdf.open(path) as doc:
        images = [info for page in doc for info in page.get_image_info(hashes=True)]
    assert len(images) == 2
    assert images[0]["digest"] == images[1]["digest"]
    assert keys(gold(kit)) == {("I01", "со", page_with(path, "Рисунок 2.")): 1}


def test_substituted_photo_has_date_outside_period(built):
    """Подменённое фото несёт дату вне периода."""
    kit = built["mini_photo_swap"]
    path = kit / "content_report.pdf"

    with pymupdf.open(path) as doc:
        [swapped] = [info for page in doc for info in page.get_image_info(hashes=True)]
    with pymupdf.open(built["mini_clean"] / "content_report.pdf") as doc:
        [original] = [info for page in doc for info in page.get_image_info(hashes=True)]
    assert swapped["digest"] != original["digest"]
    assert "15.09.2026" in pdf_text(path)
    assert keys(gold(kit)) == {("G01", "со", page_with(path, "Рисунок 1.")): 1}


def test_without_invoice_no_findings_expected(built):
    """Без счёта замечаний не ожидается."""
    kit = built["mini_no_invoice"]

    assert not (kit / "invoice.pdf").exists()
    assert gold(kit) == []
