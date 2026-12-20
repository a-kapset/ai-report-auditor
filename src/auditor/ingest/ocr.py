"""Распознавание сканов и встроенных изображений (задача 3.2).

Страница целиком идёт в OCR, если в текстовом слое меньше
`params.OCR_MIN_TEXT_CHARS` значащих символов, если самое большое изображение
занимает не меньше доли `ocr_image_area_share` из `rules/rules.yaml` или если
слой состоит из нечитаемых символов. Остальные страницы сохраняют текстовый
слой, а их встроенные изображения распознаются по отдельности в
`ImageRef.lines`.

Движок: PaddleOCR 3.x (PP-OCRv5, модель строк для кириллицы). Детектор ищет
рамки на картинке, сжатой до `params.OCR_DET_LIMIT_SIDE` по длинной стороне,
а строки распознаются по исходной картинке. По замеру 13 декабря так читаются
все четыре контрольных места. Без сжатия детектор режет строки и теряет точки
в датах, а на бухгалтерской справке не находит ни одной строки.

Строки OCR собираются тем же `build_lines`, что и строки слоя: ячейки одной
строки таблицы дают одну строку. Рамки переводятся из пикселей в пункты
видимой страницы; остальные стадии пикселей не видят.
"""

import os
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from typing import Any, Protocol

import pymupdf

from auditor.ingest import params
from auditor.ingest.lines import build_lines
from auditor.models import BBox, ImageRef, Line, Word

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class RawLine:
    """Строка, как её вернул движок OCR.

    Attributes:
        text: Распознанный текст.
        box: Рамка (x0, y0, x1, y1) в пикселях изображения, которое передали движку.
        score: Уверенность распознавания от 0 до 1.
    """

    text: str
    box: Box
    score: float


class Engine(Protocol):
    """Движок OCR: распознаёт строки на изображении."""

    def read(self, pix: pymupdf.Pixmap) -> list[RawLine]:
        """Распознаёт строки; рамки в пикселях `pix`, в любом порядке."""
        ...


class _Predictor(Protocol):
    """Что адаптер берёт от `paddleocr.PaddleOCR`: метод `predict`; в тестах записанный ответ."""

    def predict(self, image: Any, /) -> list[Any]:
        """Распознаёт картинку BGR; возвращает список из одного ответа PaddleOCR."""
        ...


def rotate_back(box: Box, angle: int, width: float, height: float) -> Box:
    """Возвращает рамку с выпрямленной картинки в координаты входной.

    Классификатор ориентации PaddleOCR поворачивает вход против часовой
    стрелки на `angle` градусов и отдаёт рамки строк в координатах
    выпрямленной картинки. Поведение проверено на PaddleOCR 3.8 по замеру на выданных сканах.

    Args:
        box: Рамка на выпрямленной картинке, пиксели.
        angle: Угол классификатора: 0, 90, 180 или 270; другой считается нулём.
        width: Ширина входной картинки, пиксели.
        height: Высота входной картинки, пиксели.

    Returns:
        Рамка (x0, y0, x1, y1) на входной картинке.
    """
    u0, v0, u1, v1 = box
    if angle == 90:
        return (width - v1, u0, width - v0, u1)
    if angle == 180:
        return (width - u1, height - v1, width - u0, height - v0)
    if angle == 270:
        return (v0, height - u1, v1, height - u0)
    return box


def _weight(lines: list[RawLine]) -> float:
    """Сколько уверенно прочитанного текста в ответе: сумма уверенности × длины строки."""
    return sum(x.score * len(x.text.strip()) for x in lines if x.score >= params.OCR_MIN_SCORE)


class PaddleEngine:
    """Адаптер PaddleOCR: картинка PyMuPDF на входе, строки в её пикселях на выходе.

    Классификатор ориентации ошибается на почти пустых страницах: лист,
    закрытый плашкой обезличивания, он повернул на 90 градусов, и строки
    прочитались боком. Поэтому, если классификатор повернул
    картинку, она читается ещё раз без поворота, и остаётся ответ, в котором
    больше уверенно прочитанного текста.

    Args:
        predictor: Объект с методом `predict`, обычно `paddleocr.PaddleOCR`
            с классификатором ориентации.
        plain: Тот же движок без классификатора для второго чтения; `None`
            означает, что повороту классификатора верят без проверки.
    """

    def __init__(self, predictor: _Predictor, plain: _Predictor | None = None) -> None:
        self._predictor = predictor
        self._plain = plain

    @classmethod
    def create(cls, device: str | None = None) -> "PaddleEngine":
        """Загружает модели PaddleOCR с настройками из `params`.

        Модели берутся из `~/.paddlex/official_models`; при первом запуске
        PaddleOCR качает их из сети. Проверка источников моделей отключена,
        чтобы запуск без сети не ждал таймаута.

        Args:
            device: `cpu` или `gpu`; `None` означает переменную `OCR_DEVICE`.

        Returns:
            Готовый движок.
        """
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        from paddleocr import PaddleOCR

        from auditor.config import load_settings

        def load(orientation: bool) -> _Predictor:
            return PaddleOCR(
                lang=params.OCR_LANG,
                device=device or load_settings().ocr_device,
                use_doc_orientation_classify=orientation,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                text_det_limit_type=params.OCR_DET_LIMIT_TYPE,
                text_det_limit_side_len=params.OCR_DET_LIMIT_SIDE,
            )

        if not params.OCR_ORIENTATION:
            return cls(load(orientation=False))
        return cls(load(orientation=True), load(orientation=False))

    def read(self, pix: pymupdf.Pixmap) -> list[RawLine]:
        """Распознаёт строки на картинке.

        Args:
            pix: Картинка PyMuPDF без альфа-канала.

        Returns:
            Строки с рамками в пикселях `pix`; если классификатор повернул
            картинку, рамки возвращены в её исходную ориентацию.
        """
        import numpy as np

        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)  # без альфа-канала
        if pix.n != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)  # серая или CMYK в RGB
        rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        bgr = rgb[:, :, ::-1].copy()  # PaddleOCR ждёт BGR, как OpenCV
        [result] = self._predictor.predict(bgr)
        angle = int((result.get("doc_preprocessor_res") or {}).get("angle", 0) or 0)
        lines = self._lines(result, angle, pix.width, pix.height)
        if angle in (90, 180, 270) and self._plain is not None:
            [second] = self._plain.predict(bgr)
            upright = self._lines(second, 0, pix.width, pix.height)
            if _weight(upright) > _weight(lines):
                return upright
        return lines

    @staticmethod
    def _lines(result: Any, angle: int, width: int, height: int) -> list[RawLine]:
        """Переводит ответ `predict` в строки с рамками в координатах входа."""
        lines = []
        for text, score, box in zip(
            result["rec_texts"], result["rec_scores"], result["rec_boxes"], strict=True
        ):
            x0, y0, x1, y1 = (float(v) for v in box)
            back = rotate_back((x0, y0, x1, y1), angle, width, height)
            lines.append(RawLine(str(text), back, float(score)))
        return lines


@cache
def engine() -> Engine:
    """Движок OCR процесса; модели загружаются при первом вызове."""
    return PaddleEngine.create()


def largest_image_share(page: pymupdf.Page) -> float:
    """Доля площади видимой страницы под самым большим изображением.

    Рамки `get_image_info` даны без учёта поворота страницы и переводятся
    в видимые координаты: без этого скан на весь лист повёрнутой страницы
    даёт 0,71 вместо 1.

    Args:
        page: Страница PyMuPDF.

    Returns:
        Доля от 0 до 1; 0, если изображений нет.
    """
    area = page.rect.width * page.rect.height
    best = 0.0
    for info in page.get_image_info():
        rect = (pymupdf.Rect(info["bbox"]) * page.rotation_matrix).normalize() & page.rect
        if not rect.is_empty:
            best = max(best, rect.width * rect.height / area)
    return best


def _unreadable(char: str) -> bool:
    """Символ без смысла в тексте: замена U+FFFD, управляющий, частный или неназначенный."""
    return char == "�" or unicodedata.category(char) in {"Cc", "Co", "Cs", "Cn"}


def needs_ocr(text: str, image_share: float, area_share: float) -> bool:
    """Решает, идёт ли страница в OCR целиком (раздел 4 архитектуры).

    Условие по площади не зависит от количества текста в слое: на сканах
    с электронной подписью в слое лежит только текст штампа.

    Args:
        text: Текст слоя страницы как есть, со штампами.
        image_share: Доля площади под самым большим изображением.
        area_share: Порог доли из `rules.yaml`.

    Returns:
        True, если значащих символов меньше `params.OCR_MIN_TEXT_CHARS`,
        если доля изображения не меньше порога или если нечитаемых символов
        не меньше доли `params.OCR_GARBLED_SHARE`.
    """
    chars = [c for c in text if not c.isspace()]
    if len(chars) < params.OCR_MIN_TEXT_CHARS or image_share >= area_share:
        return True
    return sum(map(_unreadable, chars)) / len(chars) >= params.OCR_GARBLED_SHARE


def _words(text: str, box: Box) -> list[Word]:
    """Делит строку движка на слова; ширина слова пропорциональна числу символов."""
    x0, y0, x1, y1 = box
    step = (x1 - x0) / len(text)
    return [
        Word(
            text=m.group(),
            bbox=BBox(x0=x0 + m.start() * step, y0=y0, x1=x0 + m.end() * step, y1=y1),
        )
        for m in re.finditer(r"\S+", text)
    ]


def _to_lines(raw: list[RawLine], page: int, pix: pymupdf.Pixmap, dpi: int) -> list[Line]:
    """Переводит строки движка в строки страницы с рамками в пунктах.

    Начало картинки берётся из `pix.x`, `pix.y`: у вырезки это её угол
    на странице, отрисованной с тем же dpi.
    """
    scale = 72 / dpi
    ox, oy = pix.x * scale, pix.y * scale
    words: list[Word] = []
    for item in raw:
        if item.score < params.OCR_MIN_SCORE or not item.text.strip():
            continue
        x0, y0, x1, y1 = item.box
        box = (ox + x0 * scale, oy + y0 * scale, ox + x1 * scale, oy + y1 * scale)
        words.extend(_words(item.text, box))
    return [line.model_copy(update={"channel": "ocr"}) for line in build_lines(words, page)]


def read_page(page: pymupdf.Page, number: int, ocr: Engine) -> list[Line]:
    """Распознаёт видимую страницу целиком на `params.OCR_DPI`.

    Args:
        page: Страница PyMuPDF; рендер учитывает флаг поворота.
        number: Номер страницы с 1.
        ocr: Движок OCR.

    Returns:
        Строки канала `ocr` сверху вниз с номером 0; номера раздаёт `number_lines`.
    """
    pix = page.get_pixmap(dpi=params.OCR_DPI, alpha=False)
    return _to_lines(ocr.read(pix), number, pix, params.OCR_DPI)


def read_image(page: pymupdf.Page, image: ImageRef, ocr: Engine) -> list[Line]:
    """Распознаёт встроенное изображение по вырезке на `params.CROP_DPI`.

    Args:
        page: Страница PyMuPDF, на которой лежит изображение.
        image: Изображение с рамкой в пунктах видимой страницы.
        ocr: Движок OCR.

    Returns:
        Строки канала `ocr` с рамками в пунктах страницы и номером 0.
    """
    b = image.bbox
    clip = pymupdf.Rect(b.x0, b.y0, b.x1, b.y1)
    pix = page.get_pixmap(dpi=params.CROP_DPI, clip=clip, alpha=False)
    return _to_lines(ocr.read(pix), image.page, pix, params.CROP_DPI)


def layer_boxes(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """Рамки всех слов текстового слоя в видимых координатах, включая штампы."""
    to_visible = page.rotation_matrix
    return [
        (pymupdf.Rect(raw[:4]) * to_visible).normalize()
        for raw in page.get_text("words")
        if raw[4].strip()
    ]


def merge(layer: list[Line], ocr_lines: list[Line], boxes: list[pymupdf.Rect]) -> list[Line]:
    """Добавляет к строкам слоя строки OCR, которых в слое нет.

    Строка OCR отбрасывается, если слова слоя покрывают не меньше доли
    `params.OCR_LAYER_OVERLAP` её площади: напечатанный заголовок поверх
    скана и штамп подписи уже есть в слое, причём штамп оттуда убран
    как шум и возвращаться не должен.

    Args:
        layer: Строки текстового слоя страницы.
        ocr_lines: Строки OCR той же страницы.
        boxes: Рамки слов слоя до очистки от шума (`layer_boxes`).

    Returns:
        Строки сверху вниз по середине высоты, затем слева направо.
    """
    kept = []
    for line in ocr_lines:
        b = line.bbox
        rect = pymupdf.Rect(b.x0, b.y0, b.x1, b.y1)
        area = rect.width * rect.height
        covered = sum((rect & box).get_area() for box in boxes if rect.intersects(box))
        if area <= 0 or covered / area < params.OCR_LAYER_OVERLAP:
            kept.append(line)
    merged = [*layer, *kept]
    merged.sort(key=lambda x: ((x.bbox.y0 + x.bbox.y1) / 2, x.bbox.x0))
    return merged
