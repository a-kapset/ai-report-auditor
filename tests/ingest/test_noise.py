"""Очистка шума разбора (задача 3.1, вторая часть).

Раздел 4 `docs/architecture.md`: до извлечения убираются штампы электронной
подписи, колонтитулы, символы нулевой ширины, «No» заменяется на «№».
Даты штампов не сохраняются (в контракте
для них нет поля). Виды штампов взяты из документов заказчика: оператор
со штампом «ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ» и оператор с таблицей
«Организация, сотрудник | Сертификат | Дата и время подписания».
Названия и имена в примерах вымышленные.
"""

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from auditor import ingest
from auditor.ingest.noise import (
    clean_text,
    drop_running_heads,
    fix_numero,
    is_stamp_block,
    is_stamp_line,
)
from auditor.models import BBox, Line, Page, Word
from tests.ingest.pdfs import new_page, put

SavePdf = Callable[[pymupdf.Document, str], Path]


def test_zero_width_chars_and_soft_hyphen_removed() -> None:
    """Символы нулевой ширины и мягкий перенос убираются."""
    assert clean_text("сум​ма‌ 1‍0⁠ 0﻿00­") == "сумма 10 000"


@pytest.mark.parametrize(
    "lines",
    [
        ["ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ", "Идентификатор: 1a2b3c4d-0000"],
        ["ОТПРАВЛЕНО", "ООО «Ромашка», Иванов Иван Иванович,", "ДИРЕКТОР"],
        ["01.02.25 10:15", "(MSK)"],
        ["01.02.25 10:15 (MSK)", "Сертификат 0123456789ABCDEF0123456789"],
        ["Сертификат 0123456789ABCDEF0123456789"],
        ["ПОДПИСАН", "ЗАКАЗЧИКОМ"],
        ["Документ подписан и передан через оператора ЭДО АО «Пример»"],
        ["Идентификатор документа 00000000-1111-2222"],
        ["Организация, сотрудник", "Доверенность: не требуется", "ООО «Ромашка», Иванов И. И."],
        ["Сертификат: 01ab02cd", "с 01.01.2025 по 01.01.2026"],
        ["Дата и время подписания"],
        ["01.12.2025 10:00 GMT+03:00", "Подпись соответствует файлу документа"],
    ],
)
def test_signature_stamp_block_recognized(lines: list[str]) -> None:
    """Блок штампа подписи распознаётся."""
    assert is_stamp_block(lines)


@pytest.mark.parametrize(
    "lines",
    [
        ["Документ подписан сторонами в двух экземплярах."],
        ["Сертификат соответствия выдан на срок действия договора."],
        ["ПОДПИСАНИЕ АКТА"],
        ["Договор может быть подписан посредством усиленной квалифицированной"],
        [f"строка {n} (MSK)" for n in range(8)],
        ["Вебинар прошёл 12.03.2025 в 10:00 (MSK), участвовало 40 компаний."],
        ["Вебинар прошёл 12.03.2025 в 10:00 (МСК), участвовало 40 компаний."],
    ],
)
def test_plain_text_not_taken_for_stamp(lines: list[str]) -> None:
    """Обычный текст не принимается за штамп."""
    assert not is_stamp_block(lines)


def _line(texts: list[str], y: float = 100, page: int = 1) -> Line:
    words = [
        Word(text=text, bbox=BBox(x0=20 + 40 * i, y0=y, x1=55 + 40 * i, y1=y + 12))
        for i, text in enumerate(texts)
    ]
    return Line(
        id=0,
        page=page,
        text=" ".join(texts),
        bbox=BBox(x0=20, y0=y, x1=55 + 40 * (len(texts) - 1), y1=y + 12),
        channel="text",
        words=words,
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["Счёт", "No", "15"], "Счёт № 15"),
        (["Счёт", "No.", "7"], "Счёт № 7"),
        (["Акт", "No123"], "Акт №123"),
        (["No", "comment"], "No comment"),
        (["Nokia", "3310"], "Nokia 3310"),
    ],
)
def test_no_before_number_replaced_with_numero_sign(before: list[str], after: str) -> None:
    """No перед номером заменяется на знак номера."""
    line = _line(before)

    fix_numero(line)

    assert line.text == after
    assert " ".join(word.text for word in line.words) == after


def _page(number: int, lines: list[Line], height: float = 842) -> Page:
    return Page(
        number=number,
        width=595,
        height=height,
        rotation=0,
        render_dpi=150,
        render_path=Path("p.png"),
        has_text_layer=True,
        readable=True,
        lines=lines,
        images=[],
    )


def _texts(page: Page) -> list[str]:
    return [line.text for line in page.lines]


def test_repeated_running_heads_removed() -> None:
    """Колонтитулы, повторяющиеся на страницах, убираются."""
    pages = [
        _page(
            n,
            [
                _line(["Ромашка", "Конфиденциально"], y=20, page=n),
                _line(["Текст", f"страницы{n}"], y=400, page=n),
                _line(["Страница", str(n), "из", "4"], y=810, page=n),
            ],
        )
        for n in range(1, 5)
    ]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [[f"Текст страницы{n}"] for n in range(1, 5)]


def test_different_dates_at_page_edge_are_not_running_head() -> None:
    # Шапка платёжных поручений: у каждой свои даты поступления и списания.
    """Разные даты у края страниц не считаются колонтитулом."""
    pages = [
        _page(n, [_line([f"0{n}.12.2025", f"1{n}.12.2025"], y=20, page=n)]) for n in range(1, 5)
    ]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [[f"0{n}.12.2025 1{n}.12.2025"] for n in range(1, 5)]


@pytest.mark.parametrize(
    "texts",
    [
        ["Платёжное", "поручение", "№", "{n}7"],
        ["{n}5", "декабря", "2025", "г."],
        ["Сумма", "{n}00", "руб."],
    ],
)
def test_edge_numbers_not_growing_with_page_number_are_not_running_head(texts: list[str]) -> None:
    """Числа у края, не растущие с номером страницы, не колонтитул."""
    pages = [_page(n, [_line([t.format(n=n) for t in texts], y=20, page=n)]) for n in range(1, 5)]

    drop_running_heads(pages)

    assert all(len(page.lines) == 1 for page in pages)


def test_consecutive_document_numbers_at_edge_are_not_running_head() -> None:
    # Платёжки с номерами 17–20 на страницах 1–4: номер растёт вместе со страницей.
    """Номера документов подряд у края не колонтитул."""
    pages = [
        _page(n, [_line(["Платёжное", "поручение", "№", str(n + 16)], y=20, page=n)])
        for n in range(1, 5)
    ]

    drop_running_heads(pages)

    assert all(len(page.lines) == 1 for page in pages)


@pytest.mark.parametrize(
    "texts",
    [
        ["{n}"],
        ["-", "{n}", "-"],
        ["Страница", "{n}", "из", "4"],
        ["{n}", "Конфиденциально"],
        ["Лист", "{n}"],
    ],
)
def test_page_numbering_styles_removed(texts: list[str]) -> None:
    """Виды нумерации страниц убираются."""
    pages = [_page(n, [_line([t.format(n=n) for t in texts], y=810, page=n)]) for n in range(1, 5)]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [[]] * 4


def test_offset_page_number_removed() -> None:
    # Приложение внутри PDF со своей нумерацией: на страницах 1–4 стоят номера 8–11.
    """Номер страницы со сдвигом убирается."""
    pages = [_page(n, [_line(["Стр.", str(n + 7)], y=810, page=n)]) for n in range(1, 5)]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [[]] * 4


def test_fraction_style_page_number_removed() -> None:
    """Номер страницы вида дробь убирается."""
    pages = [_page(n, [_line([f"{n}/4"], y=810, page=n)]) for n in range(1, 5)]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [[]] * 4


def test_line_in_page_middle_is_not_running_head() -> None:
    """Строка в середине страницы не считается колонтитулом."""
    pages = [_page(n, [_line(["Итого", "по", "разделу"], y=400, page=n)]) for n in range(1, 5)]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [["Итого по разделу"]] * 4


def test_line_at_top_of_single_page_is_not_running_head() -> None:
    """Строка вверху одной страницы не колонтитул."""
    pages = [_page(1, [_line(["Акт", "сдачи-приёмки"], y=20)])]
    pages += [_page(n, [_line(["Текст"], y=400, page=n)]) for n in range(2, 5)]

    drop_running_heads(pages)

    assert _texts(pages[0]) == ["Акт сдачи-приёмки"]


def test_running_heads_not_searched_in_two_page_document() -> None:
    """У двухстраничного документа колонтитулы не ищутся."""
    pages = [_page(n, [_line(["Лист", str(n)], y=810, page=n)]) for n in (1, 2)]

    drop_running_heads(pages)

    assert [_texts(page) for page in pages] == [["Лист 1"], ["Лист 2"]]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ", True),
        ("12.03.25 10:15 (MSK)", True),
        ("начало в 10:00 (MSK)", False),
        ("Документ подписан сторонами", False),
        ("ОТПРАВЛЕНО", False),
    ],
)
def test_stamp_line_inside_long_block(line: str, expected: bool) -> None:
    # Внутри чужого блока убирается только строка с фразой, которая бывает лишь в штампах:
    # служебное слово в начале строки там может оказаться обычным текстом.
    """Строка штампа внутри длинного блока распознаётся."""
    assert is_stamp_line(line) is expected


def test_signature_stamp_removed_from_page_lines(save_pdf: SavePdf) -> None:
    """Штамп подписи убирается из строк страницы."""
    doc = pymupdf.open()
    page = new_page(doc, width=400, height=400)
    put(page, 20, 40, "Счёт на оплату 15 от 01.02.2025")
    put(page, 200, 300, "ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ", size=7)
    put(page, 200, 309, "Идентификатор: 1a2b3c4d", size=7)

    parsed = ingest.parse(save_pdf(doc, "stamp.pdf"))

    assert _texts(parsed.pages[0]) == ["Счёт на оплату 15 от 01.02.2025"]
