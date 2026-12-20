from pathlib import Path

import pymupdf
import pytest
import yaml

from eval.gen.__main__ import main
from eval.gen.build import build_kit
from eval.gen.catalog import KITS
from eval.gen.kits import mini_clean

PDFS = {"contract.pdf", "act.pdf", "invoice.pdf", "content_report.pdf", "fin_report.pdf"}

# Калькуляция мини-комплекта: 1 × 40 000 + 12 × 2 500 + 4 × 7 500 + 500 × 45 = 122 500.
TOTAL = "122 500,00"


def pdf_text(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return "\n".join(page.get_text() for page in doc)


def cells(rows: list[list[str | None]]) -> list[list[str | None]]:
    """Склеивает переносы строк внутри ячеек в обычные пробелы."""
    return [[" ".join(cell.split()) if cell else cell for cell in row] for row in rows]


def first_table(path: Path, page_number: int = 1) -> list[list[str | None]]:
    with pymupdf.open(path) as doc:
        tables = doc[page_number - 1].find_tables().tables
        assert tables, f"на странице {page_number} файла {path.name} не найдено таблиц"
        return cells(tables[0].extract())


# --- Состав и воспроизводимость ---


def test_mini_kit_has_five_pdfs_and_gold(mini):
    """Мини-комплект состоит из пяти PDF и эталона."""
    assert {path.name for path in mini.iterdir()} == PDFS | {"gold.yaml"}


def test_clean_kit_gives_empty_gold(mini):
    """Чистый комплект даёт пустой эталон."""
    assert yaml.safe_load((mini / "gold.yaml").read_text(encoding="utf-8")) == []


def test_rebuild_gives_same_bytes(mini, tmp_path):
    """Повторная сборка даёт те же байты."""
    build_kit(mini_clean(), tmp_path)

    for name in PDFS:
        assert (tmp_path / name).read_bytes() == (mini / name).read_bytes(), name


def test_metadata_contains_only_generator_values(mini):
    """Метаданные содержат только значения генератора."""
    for name in PDFS:
        with pymupdf.open(mini / name) as doc:
            meta = doc.metadata
        assert meta["creator"] == "eval.gen", name
        assert meta["producer"] == "eval.gen", name
        assert meta["author"] == meta["subject"] == meta["keywords"] == "", name
        assert meta["creationDate"] == meta["modDate"] == "", name


# --- Текстовый слой ---


@pytest.mark.parametrize(
    ("name", "heading"),
    [
        ("contract.pdf", "ДОГОВОР"),
        ("act.pdf", "АКТ"),
        ("invoice.pdf", "СЧЁТ НА ОПЛАТУ"),
        ("content_report.pdf", "СОДЕРЖАТЕЛЬНЫЙ ОТЧЁТ"),
        ("fin_report.pdf", "ФИНАНСОВЫЙ ОТЧЁТ"),
    ],
)
def test_document_title_read_from_text_layer(mini, name, heading):
    """Заголовок документа читается из текстового слоя."""
    assert heading in pdf_text(mini / name)


@pytest.mark.parametrize("name", ["contract.pdf", "act.pdf", "invoice.pdf", "fin_report.pdf"])
def test_calc_total_matches_in_all_documents(mini, name):
    """Итог по калькуляции совпадает во всех документах."""
    assert TOTAL in pdf_text(mini / name)


def test_all_documents_reference_one_contract(mini):
    """Все документы ссылаются на один договор."""
    contract_number = mini_clean().contract.number

    for name in PDFS:
        assert contract_number in pdf_text(mini / name), name


# --- Таблицы ---


def test_act_table_extracted_by_cells(mini):
    """Таблица акта извлекается по ячейкам."""
    rows = first_table(mini / "act.pdf")

    # Заголовок, четыре строки калькуляции, строка «Итого».
    assert len(rows) == 6
    assert rows[1][1] == "Разработка программы семинара"
    assert rows[-1][-1] == TOTAL


def test_act_table_numbers_not_wrapped_inside_cell(mini):
    """Числа в таблице акта не переносятся внутри ячейки."""
    with pymupdf.open(mini / "act.pdf") as doc:
        rows = doc[0].find_tables().tables[0].extract()

    # Графы с 4-й по 8-ю: количества, стоимости и цена.
    for row in rows[1:]:
        for cell in row[3:]:
            assert cell is None or "\n" not in cell, row


@pytest.mark.parametrize("kit", sorted(KITS))
@pytest.mark.parametrize("name", ["contract.pdf", "act.pdf", "invoice.pdf", "fin_report.pdf"])
def test_text_layer_does_not_merge_neighboring_cells(built, kit, name):
    # find_tables собирает ячейку по знакам внутри её рамки, а разбор по словам
    # смотрит только на промежутки между знаками. Если ячейки стоят вплотную,
    # слова «1» и «40» из соседних граф сливаются в «140».
    """Текстовый слой не склеивает соседние ячейки."""
    path = built[kit] / name
    if not path.exists():
        pytest.skip(f"в комплекте {kit} нет {name}")
    with pymupdf.open(path) as doc:
        for page in doc:
            words = page.get_text("words")
            for table in page.find_tables().tables:
                for row, cells in zip(table.rows, table.extract(), strict=True):
                    rect = pymupdf.Rect(row.bbox)
                    in_row = [
                        word[4]
                        for word in words
                        if rect.contains(pymupdf.Rect(word[:4]).tl + (1, 1))
                    ]
                    expected = " ".join(cell for cell in cells if cell).split()
                    assert sorted(in_row) == sorted(expected), (page.number + 1, cells)


def test_contract_calc_extracted_by_cells(mini):
    """Калькуляция в договоре извлекается по ячейкам."""
    with pymupdf.open(mini / "contract.pdf") as doc:
        tables = [cells(table.extract()) for page in doc for table in page.find_tables().tables]

    calc = [rows for rows in tables if rows[-1][-1] == TOTAL]
    assert len(calc) == 1
    assert len(calc[0]) == 6


def test_fin_table_pages_point_to_their_primary(mini):
    """Страницы в таблице ФО ведут на свою первичку."""
    rows = first_table(mini / "fin_report.pdf")
    header = rows[0]
    refs = header.index("Подтверждающие документы")
    pages = header.index("Страницы")
    referenced = [(row[refs], row[pages]) for row in rows[1:] if row[refs]]

    assert len(referenced) == 2
    with pymupdf.open(mini / "fin_report.pdf") as doc:
        for ref, page in referenced:
            assert ref is not None and page is not None
            number = ref.split("№")[1].split()[0]
            assert f"ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № {number}" in doc[int(page) - 1].get_text(), (ref, page)


# --- Изображения ---


def test_content_report_has_one_image(mini):
    """В содержательном отчёте одно изображение."""
    with pymupdf.open(mini / "content_report.pdf") as doc:
        assert sum(len(page.get_images()) for page in doc) == 1


def test_photo_caption_contains_capture_date(mini):
    """Подпись к фото содержит дату съёмки."""
    photo = mini_clean().content_report.sections[2].photos[0]

    assert photo.shot_at.strftime("%d.%m.%Y") in pdf_text(mini / "content_report.pdf")


# --- Команда ---


def test_command_builds_kit_into_its_folder(tmp_path):
    """Команда собирает комплект в свою папку."""
    code = main(["--out", str(tmp_path), "--kit", "mini_clean"])

    assert code == 0
    assert {path.name for path in (tmp_path / "mini_clean").iterdir()} == PDFS | {"gold.yaml"}


def test_unknown_kit_gives_nonzero_code(tmp_path):
    """Неизвестный комплект даёт ненулевой код."""
    with pytest.raises(SystemExit) as exit_:
        main(["--out", str(tmp_path), "--kit", "no_such_kit"])

    assert exit_.value.code != 0
