"""Распознавание сканов и изображений (задача 3.2).

Правило «странице нужен OCR» из раздела 4 архитектуры: текста в слое меньше
10 символов, или самое большое изображение занимает не меньше доли
`ocr_image_area_share` (0,5) страницы, или слой состоит из нечитаемых символов.
Порог 0,5 и сравнение по самому большому изображению взяты из замера
13 декабря: сканы договора 3 занимают 0,62–0,66 страницы, обычные страницы
не больше 0,39, страницы с мелкими фото дают в сумме 0,62.

Страница под OCR рендерится на 300 dpi. Страница 288 × 216 пт даёт картинку
1200 × 900 пикселей, один пиксель равен 0,24 пт. Движок OCR подменён
записанными ответами (`FakeEngine`), модель в тестах не запускается.
"""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from auditor import ingest
from auditor.ingest import ocr
from auditor.ingest.ocr import PaddleEngine, RawLine, rotate_back
from tests.ingest.pdfs import FakeEngine, new_page, put, text_width

SavePdf = Callable[[pymupdf.Document, str], Path]

W, H = 288, 216
PAGE_PX = (1200, 900)
STAMP = "Документ подписан электронной подписью"


def _png(size: int = 64) -> bytes:
    """Серый PNG в клетку: картинка без текста, её содержимое тестам не важно."""
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, size, size), False)
    for y in range(size):
        for x in range(size):
            pix.set_pixel(x, y, (255 if (x // 8 + y // 8) % 2 else 0,))
    return pix.tobytes("png")


def _page(doc: pymupdf.Document) -> pymupdf.Page:
    return new_page(doc, width=W, height=H)


def _box(line: Any) -> tuple[float, float, float, float]:
    b = line.bbox
    return (b.x0, b.y0, b.x1, b.y1)


# --- Какой странице нужен OCR ---


def test_image_page_with_stamp_text_in_layer_goes_to_ocr(
    save_pdf: SavePdf, ocr_engine: FakeEngine
) -> None:
    """Страница-картинка с текстом штампа в слое уходит в OCR."""
    doc = pymupdf.open()
    page = _page(doc)
    page.insert_image(pymupdf.Rect(0, 0, W, H), stream=_png())
    put(page, 20, 205, STAMP, size=6)
    ocr_engine.answers[PAGE_PX] = [RawLine("ТАБЕЛЬ", (125, 250, 625, 300), 0.98)]

    parsed = ingest.parse(save_pdf(doc, "scan.pdf"))

    [line] = [x for x in parsed.pages[0].lines if x.channel == "ocr"]
    assert line.text == "ТАБЕЛЬ"
    assert _box(line) == pytest.approx((30, 60, 150, 72), abs=0.01)
    assert parsed.pages[0].readable


def test_empty_page_marked_unread(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Пустая страница помечена непрочитанной."""
    doc = pymupdf.open()
    _page(doc)

    parsed = ingest.parse(save_pdf(doc, "blank.pdf"))

    assert ocr_engine.calls == [PAGE_PX]
    assert parsed.pages[0].lines == []
    assert not parsed.pages[0].readable


def test_layerless_page_with_recognized_text_is_read(
    save_pdf: SavePdf, ocr_engine: FakeEngine
) -> None:
    """Страница без слоя с распознанным текстом прочитана."""
    doc = pymupdf.open()
    _page(doc)
    ocr_engine.answers[PAGE_PX] = [RawLine("Акт", (125, 250, 625, 300), 0.9)]

    parsed = ingest.parse(save_pdf(doc, "scan.pdf"))

    assert parsed.pages[0].readable
    assert [x.text for x in parsed.pages[0].lines] == ["Акт"]


def test_page_with_text_and_small_image_skips_ocr(
    save_pdf: SavePdf, ocr_engine: FakeEngine
) -> None:
    """Страница с текстом и мелкой картинкой не уходит в OCR."""
    doc = pymupdf.open()
    page = _page(doc)
    put(page, 20, 30, "Текст отчёта о работе")
    page.insert_image(pymupdf.Rect(150, 40, 270, 130), stream=_png())  # 0,17 страницы

    parsed = ingest.parse(save_pdf(doc, "report.pdf"))

    assert PAGE_PX not in ocr_engine.calls
    assert {x.channel for x in parsed.pages[0].lines} == {"text"}


@pytest.mark.parametrize(("width", "goes_to_ocr"), [(158.4, True), (129.6, False)])
def test_half_page_area_threshold(
    save_pdf: SavePdf, ocr_engine: FakeEngine, width: float, goes_to_ocr: bool
) -> None:
    # 158,4 × 216 пт занимают 0,55 страницы, 129,6 × 216 пт занимают 0,45.
    """Порог площади изображения равен половине страницы."""
    doc = pymupdf.open()
    page = _page(doc)
    page.insert_image(pymupdf.Rect(0, 0, width, H), stream=_png())
    put(page, 180, 30, "Текст отчёта о работе")

    ingest.parse(save_pdf(doc, "half.pdf"))

    assert (PAGE_PX in ocr_engine.calls) is goes_to_ocr


def test_area_threshold_uses_largest_image(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    # Четыре фото по 0,23 страницы, вместе 0,9: обычная страница отчёта с фотографиями.
    """Порог площади считается по самому большому изображению."""
    doc = pymupdf.open()
    page = _page(doc)
    for rect in [(0, 0, 140, 100), (145, 0, 285, 100), (0, 110, 140, 210), (145, 110, 285, 210)]:
        page.insert_image(pymupdf.Rect(*rect), stream=_png())
    put(page, 20, 106, "Фото сотрудников на рабочих местах", size=4)

    ingest.parse(save_pdf(doc, "photos.pdf"))

    assert PAGE_PX not in ocr_engine.calls


def test_image_share_on_rotated_page_computed_after_rotation(
    save_pdf: SavePdf,
) -> None:
    # Скан на весь лист в неповёрнутых координатах; без пересчёта доля выходит 0,75.
    """Доля изображения на повёрнутой странице считается после поворота."""
    doc = pymupdf.open()
    page = new_page(doc, width=H, height=W)
    page.insert_image(pymupdf.Rect(0, 0, H, W), stream=_png())
    page.set_rotation(90)
    path = save_pdf(doc, "rotated.pdf")

    with pymupdf.open(path) as pdf:
        assert ocr.largest_image_share(pdf[0]) == pytest.approx(1.0, abs=0.01)


def test_unreadable_text_layer_goes_to_ocr() -> None:
    """Нечитаемый текстовый слой уходит в OCR."""
    assert ocr.needs_ocr(text="�" * 40 + " ab", image_share=0.0, area_share=0.5)
    assert not ocr.needs_ocr(text="Счёт на оплату № 12", image_share=0.0, area_share=0.5)


def test_layer_shorter_than_ten_chars_goes_to_ocr() -> None:
    """Слой короче десяти символов уходит в OCR."""
    assert ocr.needs_ocr(text=" 1 \n 2 ", image_share=0.0, area_share=0.5)


# --- Строки OCR ---


def test_ocr_line_bbox_on_rotated_page_in_visible_coordinates(
    save_pdf: SavePdf, ocr_engine: FakeEngine
) -> None:
    """Рамка строки OCR на повёрнутой странице дана в видимых координатах."""
    doc = pymupdf.open()
    new_page(doc, width=H, height=W).set_rotation(90)
    ocr_engine.answers[PAGE_PX] = [RawLine("ТАБЕЛЬ", (125, 250, 625, 300), 0.98)]

    parsed = ingest.parse(save_pdf(doc, "rotated.pdf"))

    [line] = parsed.pages[0].lines
    assert _box(line) == pytest.approx((30, 60, 150, 72), abs=0.01)


def test_ocr_line_words_split_bbox_by_char_count(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Слова строки OCR делят рамку по числу символов."""
    doc = pymupdf.open()
    _page(doc)
    ocr_engine.answers[PAGE_PX] = [RawLine("10.11.2025 12:200", (125, 250, 550, 300), 0.9)]

    parsed = ingest.parse(save_pdf(doc, "photo.pdf"))

    [line] = parsed.pages[0].lines
    assert line.channel == "ocr"
    assert [w.text for w in line.words] == ["10.11.2025", "12:200"]
    # Рамка 30–132 пт, 17 символов: первое слово занимает 10, второе начинается с 12-го.
    first, second = (w.bbox for w in line.words)
    assert (first.x0, first.x1) == pytest.approx((30, 30 + 102 * 10 / 17), abs=0.01)
    assert (second.x0, second.x1) == pytest.approx((30 + 102 * 11 / 17, 132), abs=0.01)


def test_table_row_cells_form_one_line(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Ячейки одной строки таблицы собираются в одну строку."""
    doc = pymupdf.open()
    _page(doc)
    ocr_engine.answers[PAGE_PX] = [
        RawLine("1500-00", (600, 250, 750, 300), 0.9),
        RawLine("Руководитель", (125, 250, 425, 300), 0.9),
    ]

    parsed = ingest.parse(save_pdf(doc, "table.pdf"))

    [line] = parsed.pages[0].lines
    assert line.text == "Руководитель 1500-00"
    assert _box(line) == pytest.approx((30, 60, 180, 72), abs=0.01)


def test_low_confidence_line_dropped(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Строка с низкой уверенностью отбрасывается."""
    doc = pymupdf.open()
    _page(doc)
    ocr_engine.answers[PAGE_PX] = [
        RawLine("Акт", (125, 250, 625, 300), 0.95),
        RawLine("~#~", (125, 500, 625, 550), 0.2),
    ]

    parsed = ingest.parse(save_pdf(doc, "noise.pdf"))

    assert [x.text for x in parsed.pages[0].lines] == ["Акт"]


def test_layer_line_not_duplicated_by_ocr_line(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    # Скан договора 3: напечатанный заголовок лежит в слое поверх картинки.
    """Строка слоя не дублируется строкой OCR."""
    title = "Поручение на перевод"
    doc = pymupdf.open()
    page = _page(doc)
    page.insert_image(pymupdf.Rect(0, 0, W, H), stream=_png())
    put(page, 40, 50, title, size=10)
    x1 = 40 + text_width(title)
    to_px = 300 / 72
    ocr_engine.answers[PAGE_PX] = [
        RawLine("Поручение на перевсд", (40 * to_px, 40 * to_px, x1 * to_px, 53 * to_px), 0.9),
        RawLine("ИСПОЛНЕН", (125, 600, 425, 650), 0.9),
    ]

    parsed = ingest.parse(save_pdf(doc, "scan.pdf"))

    texts = [(x.text, x.channel) for x in parsed.pages[0].lines]
    assert texts == [(title, "text"), ("ИСПОЛНЕН", "ocr")]


def test_ocr_line_numbers_continue_layer_numbers(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Номера строк OCR продолжают номера слоя."""
    doc = pymupdf.open()
    put(_page(doc), 20, 30, "Финансовый отчёт за март")
    _page(doc)
    ocr_engine.answers[PAGE_PX] = [
        RawLine("Бухгалтерская справка", (125, 250, 625, 300), 0.9),
        RawLine("Итого", (125, 500, 625, 550), 0.9),
    ]

    parsed = ingest.parse(save_pdf(doc, "fo.pdf"))

    ids = [x.id for p in parsed.pages for x in p.lines]
    assert ids == [1, 2, 3]
    assert parsed.pages[1].lines[0].page == 2


# --- Встроенные изображения ---


def test_image_on_text_page_recognized_into_image_lines(
    save_pdf: SavePdf, ocr_engine: FakeEngine
) -> None:
    # Вырезка 120 × 90 пт на 300 dpi: 500 × 375 пикселей. Края кратны 7,2 пт (30 пикселям),
    # иначе рамка вырезки округляется до целого пикселя и размер выходит 500 × 376.
    """Изображение на странице с текстом распознаётся в строки изображения."""
    doc = pymupdf.open()
    page = _page(doc)
    put(page, 20, 15, "Скриншот отчёта сервиса")
    page.insert_image(pymupdf.Rect(150, 21.6, 270, 111.6), stream=_png())
    ocr_engine.answers[(500, 375)] = [RawLine("01.10.2025", (50, 100, 250, 125), 0.9)]

    parsed = ingest.parse(save_pdf(doc, "report.pdf"))

    [image] = parsed.pages[0].images
    [line] = image.lines
    assert line.text == "01.10.2025"
    assert line.channel == "ocr"
    assert _box(line) == pytest.approx((162, 45.6, 210, 51.6), abs=0.01)
    assert "01.10.2025" not in [x.text for x in parsed.pages[0].lines]
    assert line.id == parsed.pages[0].lines[-1].id + 1


def test_image_on_ocr_page_not_recognized_twice(save_pdf: SavePdf, ocr_engine: FakeEngine) -> None:
    """Изображение на странице под OCR не распознаётся второй раз."""
    doc = pymupdf.open()
    page = _page(doc)
    page.insert_image(pymupdf.Rect(0, 0, W, H), stream=_png())
    ocr_engine.answers[PAGE_PX] = [RawLine("ТАБЕЛЬ", (125, 250, 625, 300), 0.98)]

    parsed = ingest.parse(save_pdf(doc, "scan.pdf"))

    assert ocr_engine.calls == [PAGE_PX]
    assert [image.lines for image in parsed.pages[0].images] == [[]]


# --- Кеш ---


def test_after_ocr_parameter_change_reparsed(
    save_pdf: SavePdf, ocr_engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После смены параметра OCR документ разбирается заново."""
    doc = pymupdf.open()
    _page(doc)
    path = save_pdf(doc, "blank.pdf")
    ingest.parse(path)
    monkeypatch.setattr("auditor.ingest.params.OCR_DET_LIMIT_SIDE", 1280)

    ingest.parse(path)

    assert ocr_engine.calls == [PAGE_PX, PAGE_PX]


def test_after_area_threshold_change_reparsed(
    save_pdf: SavePdf, ocr_engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После смены порога площади документ разбирается заново."""
    doc = pymupdf.open()
    page = _page(doc)
    page.insert_image(pymupdf.Rect(0, 0, 158.4, H), stream=_png())  # 0,55 страницы
    put(page, 180, 30, "Текст отчёта о работе")
    path = save_pdf(doc, "half.pdf")
    ingest.parse(path)
    monkeypatch.setattr("auditor.ingest.params.ocr_area_share", lambda: 0.6)

    ingest.parse(path)

    # Первый разбор: страница целиком (1200 × 900). Второй, уже не из кеша: при пороге 0,6
    # страница остаётся текстовой, и распознаётся вырезка 158,4 × 216 пт (660 × 900).
    assert ocr_engine.calls == [PAGE_PX, (660, 900)]


# --- Ориентация и адаптер PaddleOCR ---
# Значения сняты с PaddleOCR 3.8 на боковой странице: классификатор
# ориентации поворачивает вход против часовой стрелки на `angle` градусов и отдаёт
# рамки в координатах выпрямленной картинки. Вход 1169 × 827 при угле 90.


@pytest.mark.parametrize(
    ("angle", "size", "box", "expected"),
    [
        (0, (827, 1169), (233, 1087, 352, 1106), (233, 1087, 352, 1106)),
        (90, (1169, 827), (234, 1090, 352, 1107), (62, 234, 79, 352)),
        (180, (827, 1169), (235, 1090, 353, 1107), (474, 62, 592, 79)),
        (270, (1169, 827), (235, 1089, 353, 1106), (1089, 474, 1106, 592)),
    ],
)
def test_bbox_after_classifier_rotation_returned_to_input_coordinates(
    angle: int,
    size: tuple[int, int],
    box: tuple[int, int, int, int],
    expected: tuple[int, int, int, int],
) -> None:
    """Рамка после поворота классификатором возвращается в координаты входа."""
    assert rotate_back(box, angle, *size) == pytest.approx(expected)


class _Predictor:
    """Ответ `PaddleOCR.predict` в том виде, как его отдаёт PaddleOCR 3.8."""

    def __init__(self, angle: int) -> None:
        self.angle = angle

    def predict(self, image: Any) -> list[dict[str, Any]]:
        return [
            {
                "rec_texts": ["10.11.2025 12:200", "шум"],
                "rec_scores": [0.97, 0.1],
                "rec_boxes": [[234, 1090, 352, 1107], [0, 0, 5, 5]],
                "doc_preprocessor_res": {"angle": self.angle},
            }
        ]


def test_paddleocr_adapter_returns_bboxes_in_input_coordinates() -> None:
    """Адаптер PaddleOCR отдаёт рамки в координатах входа."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 1169, 827), False)

    lines = PaddleEngine(_Predictor(angle=90)).read(pix)

    first = lines[0]
    assert (first.text, first.box) == ("10.11.2025 12:200", (62, 234, 79, 352))
    assert first.score == pytest.approx(0.97)
    assert len(lines) == 2


class _Answer:
    """Записанный ответ `predict` с заданными строками и углом классификатора."""

    def __init__(self, texts: list[tuple[str, float]], angle: int | None) -> None:
        self.texts = texts
        self.angle = angle
        self.calls = 0

    def predict(self, image: Any) -> list[dict[str, Any]]:
        self.calls += 1
        result: dict[str, Any] = {
            "rec_texts": [t for t, _ in self.texts],
            "rec_scores": [s for _, s in self.texts],
            "rec_boxes": [[10, 10 + 20 * i, 200, 25 + 20 * i] for i in range(len(self.texts))],
        }
        if self.angle is not None:
            result["doc_preprocessor_res"] = {"angle": self.angle}
        return [result]


# Случай из замера: лист почти целиком закрыт серой плашкой, классификатор ориентации
# ошибся на 90 градусов, и строки прочитаны боком. Тексты строк вымышленные.
GARBAGE = [("", 0.0), ("1", 0.27), ("ф", 0.31), ("", 0.0)]
UPRIGHT = [
    ("Свидетельство о регистрации компании", 0.97),
    ("Регистрационный номер и дата выдачи", 0.99),
]


def test_orientation_classifier_error_fixed_by_read_without_rotation() -> None:
    """Ошибка классификатора ориентации исправляется чтением без поворота."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 600), False)
    rotated, plain = _Answer(GARBAGE, angle=90), _Answer(UPRIGHT, angle=None)

    lines = PaddleEngine(rotated, plain).read(pix)

    assert [x.text for x in lines] == [t for t, _ in UPRIGHT]
    assert lines[0].box == (10, 10, 200, 25)


def test_sideways_scan_stays_rotated_if_reads_better() -> None:
    """Боковой скан остаётся повёрнутым, если так читается лучше."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 600, 400), False)
    rotated, plain = _Answer(UPRIGHT, angle=90), _Answer(GARBAGE, angle=None)

    lines = PaddleEngine(rotated, plain).read(pix)

    assert [x.text for x in lines] == [t for t, _ in UPRIGHT]
    assert lines[0].box == (575, 10, 590, 200)  # рамка возвращена с поворота на 90


def test_without_rotation_second_read_not_needed() -> None:
    """Без поворота второе чтение не нужно."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 600), False)
    rotated, plain = _Answer(UPRIGHT, angle=0), _Answer(GARBAGE, angle=None)

    PaddleEngine(rotated, plain).read(pix)

    assert plain.calls == 0


# --- Настоящий движок ---


@pytest.mark.skipif(
    os.environ.get("AUDITOR_OCR_SMOKE") != "1",
    reason="нужны модели PaddleOCR на диске; запуск: AUDITOR_OCR_SMOKE=1",
)
def test_real_paddleocr_reads_time_on_image() -> None:
    """Настоящий PaddleOCR читает время на картинке."""
    doc = pymupdf.open()
    page = _page(doc)
    put(page, 30, 100, "10.11.2025 12:200", size=24)
    pix = page.get_pixmap(dpi=300, alpha=False)

    lines = PaddleEngine.create().read(pix)

    assert any("12:200" in x.text.replace(" ", "") for x in lines)
