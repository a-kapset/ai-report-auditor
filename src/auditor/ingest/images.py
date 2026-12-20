"""Вырезка встроенных изображений страницы и их pHash.

Изображение вырезается, если занимает не меньше доли
`params.IMAGE_MIN_AREA_SHARE` площади страницы: мельче лежат логотипы,
подписи и QR-коды. Изображения на всю страницу тоже вырезаются; распознавать
вырезку или страницу целиком, решает OCR (задача 3.2). Вырезка рендерится
с тем, что нарисовано поверх изображения, как её видит читатель.

pHash считается тем же способом, что и в пакете `imagehash`: серое изображение
32×32, двумерное DCT, 64 низкие частоты сравниваются с их медианой,
биты записываются 16 шестнадцатеричными знаками. Пакет не подключён, чтобы
не тянуть numpy и scipy; из-за другого
сглаживания при уменьшении значения с `imagehash` побитно не совпадают.
"""

import math
import statistics
from collections.abc import Sequence
from pathlib import Path

import pymupdf

from auditor.ingest import params
from auditor.models import BBox, ImageRef, Page

_HASH_SIDE = 32
"""Сторона серого изображения для pHash, как в `imagehash`."""

_LOW = 8
"""Число низких частот по каждой оси: 8 × 8 = 64 бита."""

_COS = [
    [math.cos(math.pi * k * (2 * n + 1) / (2 * _HASH_SIDE)) for n in range(_HASH_SIDE)]
    for k in range(_LOW)
]
"""Косинусы DCT-II для 8 низких частот."""


def dct_hash(pixels: Sequence[int]) -> str:
    """Считает pHash серого изображения 32×32.

    Args:
        pixels: 1024 яркости построчно, сверху вниз и слева направо.

    Returns:
        64 бита (низкие частоты по вертикали и горизонтали, построчно), записанные
        16 шестнадцатеричными знаками; бит равен 1, если коэффициент выше медианы.

    Raises:
        ValueError: Пикселей не 1024.
    """
    if len(pixels) != _HASH_SIDE * _HASH_SIDE:
        raise ValueError(f"нужно {_HASH_SIDE * _HASH_SIDE} пикселей, получено {len(pixels)}")
    rows = [pixels[i * _HASH_SIDE : (i + 1) * _HASH_SIDE] for i in range(_HASH_SIDE)]
    by_rows = [[sum(c * x for c, x in zip(cos, row, strict=True)) for cos in _COS] for row in rows]
    low = [
        [sum(c * by_rows[n][h] for n, c in enumerate(_COS[v])) for h in range(_LOW)]
        for v in range(_LOW)
    ]
    # Округление убирает погрешность вычислений: у ровного изображения
    # высокие частоты должны быть нулями, а не шумом вокруг нуля.
    values = [round(value, 6) for row in low for value in row]
    median = statistics.median(values)
    bits = "".join("1" if value > median else "0" for value in values)
    return f"{int(bits, 2):016x}"


def _phash(page: pymupdf.Page, clip: pymupdf.Rect) -> str:
    """Считает pHash области страницы в видимых координатах."""
    scale = 2 * _HASH_SIDE / max(clip.width, clip.height)
    matrix = pymupdf.Matrix(scale, scale)
    gray = page.get_pixmap(matrix=matrix, clip=clip, colorspace=pymupdf.csGRAY)
    small = pymupdf.Pixmap(gray, _HASH_SIDE, _HASH_SIDE, None)
    return dct_hash(list(small.samples)[: _HASH_SIDE * _HASH_SIDE])


def page_images(page: pymupdf.Page, number: int, render_dir: Path, staging: Path) -> list[ImageRef]:
    """Вырезает крупные изображения страницы во временный каталог кеша.

    Рамки берутся из `get_image_info` и переводятся в видимые координаты;
    одинаковые рамки (изображение и его маска) дают одну вырезку. Изображения
    идут сверху вниз, затем слева направо.

    Args:
        page: Страница PyMuPDF.
        number: Номер страницы с 1.
        render_dir: Каталог записи кеша, куда вырезки попадут после переноса.
        staging: Временный каталог, куда вырезки пишутся сейчас.

    Returns:
        Изображения с пустым `id` и пустыми `lines`; номера раздаёт `number_images`,
        строки добавляет OCR (задача 3.2).
    """
    to_visible = page.rotation_matrix
    area = page.rect.width * page.rect.height
    boxes: dict[tuple[float, ...], pymupdf.Rect] = {}
    for info in page.get_image_info():
        rect = (pymupdf.Rect(info["bbox"]) * to_visible).normalize() & page.rect
        if rect.is_empty or rect.width * rect.height < params.IMAGE_MIN_AREA_SHARE * area:
            continue
        boxes.setdefault(tuple(round(v, 1) for v in rect), rect)
    images = []
    ordered = sorted(boxes.values(), key=lambda r: (r.y0, r.x0))
    for index, rect in enumerate(ordered, start=1):
        name = f"p{number:03d}_i{index:02d}.png"
        page.get_pixmap(dpi=params.CROP_DPI, clip=rect, alpha=False).save(staging / name)
        images.append(
            ImageRef(
                id="",
                page=number,
                bbox=BBox(x0=rect.x0, y0=rect.y0, x1=rect.x1, y1=rect.y1),
                path=render_dir / name,
                phash=_phash(page, rect),
                lines=[],
            )
        )
    return images


def number_images(doc_id: str, pages: Sequence[Page]) -> None:
    """Раздаёт изображениям документа идентификаторы `img:<doc_id>:<n>` с 1.

    Args:
        doc_id: Идентификатор документа.
        pages: Страницы документа по порядку; изображения меняются на месте.
    """
    counter = 0
    for page in pages:
        for image in page.images:
            counter += 1
            image.id = f"img:{doc_id}:{counter}"
