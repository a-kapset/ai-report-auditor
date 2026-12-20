"""Вырезка встроенных изображений и их pHash (задача 3.1, вторая часть).

Порог вырезки (2 % площади страницы) и dpi вырезки (300) взяты из плана
задачи 3.1 по замеру на документах заказчика: мельче 2 % лежат логотипы,
подписи и QR-коды. Изображения на всю страницу тоже вырезаются: распознавать
вырезку или страницу целиком, решает задача 3.2.
"""

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from auditor import ingest
from auditor.ingest.images import dct_hash
from tests.ingest.pdfs import new_page

SavePdf = Callable[[pymupdf.Document, str], Path]

CROP_DPI = 300


def _png(pattern: str, size: int = 64) -> bytes:
    """Серый PNG: `checker` клетка 8×8, `blocks` блоки, `gradient` перепад, `flat` ровный."""
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, size, size), False)
    for y in range(size):
        for x in range(size):
            if pattern == "checker":
                value = 255 if (x // 8 + y // 8) % 2 else 0
            elif pattern == "blocks":
                value = 255 if (x < size * 5 // 8) != (y < size * 3 // 8) else 0
            elif pattern == "gradient":
                value = x * 255 // (size - 1)
            else:
                value = 128
            pix.set_pixel(x, y, (value,))
    return pix.tobytes("png")


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def test_large_image_cropped(save_pdf: SavePdf) -> None:
    """Крупное изображение вырезается."""
    doc = pymupdf.open()
    page = new_page(doc, width=300, height=200)
    page.insert_image(pymupdf.Rect(20, 30, 170, 130), stream=_png("checker"))
    path = save_pdf(doc, "big.pdf")

    parsed = ingest.parse(path)

    [image] = parsed.pages[0].images
    assert image.id == f"img:{parsed.doc_id}:1"
    assert image.page == 1
    box = image.bbox
    assert (box.x0, box.y0, box.x1, box.y1) == pytest.approx((20, 30, 170, 130), abs=0.5)
    assert image.path.is_file()
    crop = pymupdf.Pixmap(str(image.path))
    assert crop.width == pytest.approx(150 * CROP_DPI / 72, abs=2)
    assert crop.height == pytest.approx(100 * CROP_DPI / 72, abs=2)
    assert image.lines == []


def test_small_image_not_cropped(save_pdf: SavePdf) -> None:
    # 20×20 пт на странице 300×200: 0,7 % площади, как логотип или QR-код.
    """Мелкое изображение не вырезается."""
    doc = pymupdf.open()
    page = new_page(doc, width=300, height=200)
    page.insert_image(pymupdf.Rect(20, 30, 40, 50), stream=_png("checker"))

    parsed = ingest.parse(save_pdf(doc, "logo.pdf"))

    assert parsed.pages[0].images == []


def test_full_page_image_cropped(save_pdf: SavePdf) -> None:
    """Изображение на всю страницу вырезается."""
    doc = pymupdf.open()
    page = new_page(doc, width=300, height=200)
    page.insert_image(page.rect, stream=_png("gradient"))

    parsed = ingest.parse(save_pdf(doc, "scan.pdf"))

    assert len(parsed.pages[0].images) == 1


def test_image_bbox_on_rotated_page_in_visible_coordinates(
    save_pdf: SavePdf,
) -> None:
    """Рамка изображения на повёрнутой странице дана в видимых координатах."""
    doc = pymupdf.open()
    page = new_page(doc, width=300, height=200)
    page.insert_image(pymupdf.Rect(20, 30, 170, 130), stream=_png("checker"))
    page.set_rotation(90)

    [image] = ingest.parse(save_pdf(doc, "rot.pdf")).pages[0].images

    # Поворот на 90° по часовой: видимый x = высота − y, видимый y = x.
    box = image.bbox
    assert (box.x0, box.y0, box.x1, box.y1) == pytest.approx((70, 20, 170, 170), abs=0.5)
    crop = pymupdf.Pixmap(str(image.path))
    assert crop.width < crop.height


def test_image_numbers_sequential_top_to_bottom(save_pdf: SavePdf) -> None:
    """Номера изображений сквозные сверху вниз."""
    doc = pymupdf.open()
    first = new_page(doc, width=300, height=300)
    first.insert_image(pymupdf.Rect(20, 160, 120, 260), stream=_png("gradient"))
    first.insert_image(pymupdf.Rect(20, 20, 120, 120), stream=_png("checker"))
    second = new_page(doc, width=300, height=300)
    second.insert_image(pymupdf.Rect(20, 20, 120, 120), stream=_png("flat"))

    parsed = ingest.parse(save_pdf(doc, "many.pdf"))

    ids = [image.id for page in parsed.pages for image in page.images]
    assert ids == [f"img:{parsed.doc_id}:{n}" for n in (1, 2, 3)]
    top, bottom = parsed.pages[0].images
    assert top.bbox.y0 < bottom.bbox.y0


def test_phash_of_sixteen_hex_digits(save_pdf: SavePdf) -> None:
    """phash состоит из шестнадцати шестнадцатеричных знаков."""
    doc = pymupdf.open()
    new_page(doc).insert_image(pymupdf.Rect(20, 20, 220, 180), stream=_png("checker"))

    [image] = ingest.parse(save_pdf(doc, "hash.pdf")).pages[0].images

    assert len(image.phash) == 16
    assert set(image.phash) <= set("0123456789abcdef")


def test_same_images_of_different_size_give_close_phash(save_pdf: SavePdf) -> None:
    # pHash смотрит на низкие частоты, поэтому картинка с крупными формами, не шахматка:
    # у шахматки с клеткой 8 пикселей энергия на сетке 32×32 лежит вне 8 низких частот.
    """Одинаковые картинки разного размера дают близкий phash."""
    doc = pymupdf.open()
    page = new_page(doc, width=400, height=300)
    page.insert_image(pymupdf.Rect(10, 10, 110, 110), stream=_png("blocks"))
    page.insert_image(pymupdf.Rect(150, 10, 350, 210), stream=_png("blocks"))

    small, large = ingest.parse(save_pdf(doc, "same.pdf")).pages[0].images

    assert _hamming(small.phash, large.phash) <= 6


def test_different_images_give_distant_phash(save_pdf: SavePdf) -> None:
    """Разные картинки дают далёкий phash."""
    doc = pymupdf.open()
    page = new_page(doc, width=400, height=300)
    page.insert_image(pymupdf.Rect(10, 10, 160, 160), stream=_png("blocks"))
    page.insert_image(pymupdf.Rect(200, 10, 350, 160), stream=_png("gradient"))

    blocks, gradient = ingest.parse(save_pdf(doc, "diff.pdf")).pages[0].images

    assert _hamming(blocks.phash, gradient.phash) >= 16


def test_flat_image_gives_only_dc_bit() -> None:
    # У ровного изображения из 64 низких частот DCT ненулевая только постоянная
    # составляющая; она выше медианы (0), остальные нет: старший бит из 64.
    """Ровная картинка даёт только бит постоянной составляющей."""
    assert dct_hash([100] * (32 * 32)) == "8000000000000000"


def test_missing_crop_triggers_reparse(save_pdf: SavePdf) -> None:
    """Пропавшая вырезка вызывает повторный разбор."""
    doc = pymupdf.open()
    new_page(doc).insert_image(pymupdf.Rect(20, 20, 220, 180), stream=_png("checker"))
    path = save_pdf(doc, "crop.pdf")
    [image] = ingest.parse(path).pages[0].images
    image.path.unlink()

    [again] = ingest.parse(path).pages[0].images

    assert again.path.is_file()
