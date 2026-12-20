"""Параметры разбора и версия модуля; от них зависит ключ кеша.

Остальные модули стадии читают константы через модуль (`params.RENDER_DPI`),
а не импортом имени: так подмена значения в тесте действует на разбор,
а ключ кеша меняется вместе с параметром.

Здесь лежат только параметры самого разбора. Пороги, которые уже записаны
в `rules/rules.yaml` (доля площади изображения для OCR), читаются оттуда
функцией и тоже входят в ключ кеша.
"""

from typing import Any

from auditor.config import load_rules

INGEST_VERSION = "3.2.0"
"""Версия модуля разбора; повышается при любой правке, которая меняет результат."""

RENDER_DPI = 150
"""Dpi PNG страницы для отчёта; страницы под OCR рендерятся отдельно, на `OCR_DPI`."""

LINE_OVERLAP = 0.5
"""Доля высоты меньшего из двух, на которую слово должно перекрывать строку по вертикали."""

SUBLINE_SHARE = 0.3
"""Доля высоты слова: при меньшем сдвиге центров два слова стоят в одной строке текста."""

CELL_GAP_SHARE = 0.5
"""Доля высоты слова: разрыв шире него отделяет текст соседних ячеек."""

COLUMN_OVERLAP_SHARE = 0.5
"""Доля ширины более узкого куска строки, на которую куски перекрываются в одном столбце."""

RULING_EDGE = 0.5
"""Насколько граница ячейки должна отстоять от краёв слова, чтобы считаться внутренней, пт."""

RULING_MAX_WIDTH = 1.0
"""Толщина, до которой отрезок или прямоугольник считается линией, пт."""

RULING_MIN_HEIGHT = 2.0
"""Высота, начиная с которой вертикальный отрезок считается границей ячейки, пт."""

RULING_WORD_SHARE = 0.5
"""Доля высоты слова, которую линия должна перекрывать, чтобы делить его."""

GAP_TOLERANCE = 0.3
"""Допуск, с которым линия считается проходящей между символами, а не через символ, пт."""

DARK_LEVEL = 0.6
"""Средняя яркость цвета (0 чёрный, 1 белый), ниже которой линия считается видимой."""

IMAGE_MIN_AREA_SHARE = 0.02
"""Доля площади страницы, начиная с которой встроенное изображение вырезается."""

CROP_DPI = 300
"""Dpi вырезки изображения; нижняя граница диапазона для OCR мелкого текста (260–400)."""

STAMP_MAX_LINES = 6
"""Больше строк в текстовом блоке штамп подписи не занимает; длинный блок не штамп."""

HEAD_ZONE_SHARE = 0.08
"""Доля высоты страницы у верхнего и нижнего края, где ищутся колонтитулы."""

HEAD_MIN_PAGES = 3
"""Минимум страниц с одной строкой у края, чтобы считать её колонтитулом."""

HEAD_PAGE_SHARE = 0.5
"""Доля страниц документа, на которых должна повториться строка колонтитула."""

OCR_DPI = 300
"""Dpi рендера страницы под OCR; на нём в замере прочитаны все контрольные места."""

OCR_LANG = "ru"
"""Язык PaddleOCR: детектор PP-OCRv5 и модель строк для кириллицы."""

OCR_DET_LIMIT_TYPE = "max"
"""Как детектор масштабирует картинку: `max` сжимает длинную сторону до предела."""

OCR_DET_LIMIT_SIDE = 960
"""Предел стороны для детектора, пиксели. Замер 3.2: при 736, 1280, 1600 и без сжатия
период на скриншоте читается с ошибкой, без сжатия на справке нет ни одной строки."""

OCR_ORIENTATION = True
"""Включить классификатор ориентации страницы; добавляет меньше секунды на страницу."""

OCR_MIN_SCORE = 0.5
"""Строка движка с уверенностью ниже порога отбрасывается."""

OCR_MIN_TEXT_CHARS = 10
"""Меньше значащих символов в слое: страница идёт в OCR целиком (раздел 4 архитектуры)."""

OCR_GARBLED_SHARE = 0.3
"""Доля нечитаемых символов слоя, с которой страница идёт в OCR целиком."""

OCR_LAYER_OVERLAP = 0.5
"""Доля площади строки OCR под словами слоя, с которой строка считается повтором слоя."""


def ocr_area_share() -> float:
    """Порог доли площади самого большого изображения из `rules/rules.yaml`.

    Returns:
        Значение `common.ocr_image_area_share`.
    """
    return load_rules().common.ocr_image_area_share


def cache_params() -> dict[str, Any]:
    """Собирает параметры разбора для ключа кеша.

    Значения читаются в момент вызова, поэтому подмена константы
    сразу меняет ключ.

    Returns:
        Словарь параметров, которые влияют на результат разбора.
    """
    return {
        "render_dpi": RENDER_DPI,
        "line_overlap": LINE_OVERLAP,
        "subline_share": SUBLINE_SHARE,
        "cell_gap_share": CELL_GAP_SHARE,
        "column_overlap_share": COLUMN_OVERLAP_SHARE,
        "ruling_edge": RULING_EDGE,
        "ruling_max_width": RULING_MAX_WIDTH,
        "ruling_min_height": RULING_MIN_HEIGHT,
        "ruling_word_share": RULING_WORD_SHARE,
        "gap_tolerance": GAP_TOLERANCE,
        "dark_level": DARK_LEVEL,
        "image_min_area_share": IMAGE_MIN_AREA_SHARE,
        "crop_dpi": CROP_DPI,
        "stamp_max_lines": STAMP_MAX_LINES,
        "head_zone_share": HEAD_ZONE_SHARE,
        "head_min_pages": HEAD_MIN_PAGES,
        "head_page_share": HEAD_PAGE_SHARE,
        "ocr_dpi": OCR_DPI,
        "ocr_lang": OCR_LANG,
        "ocr_det_limit_type": OCR_DET_LIMIT_TYPE,
        "ocr_det_limit_side": OCR_DET_LIMIT_SIDE,
        "ocr_orientation": OCR_ORIENTATION,
        "ocr_min_score": OCR_MIN_SCORE,
        "ocr_min_text_chars": OCR_MIN_TEXT_CHARS,
        "ocr_garbled_share": OCR_GARBLED_SHARE,
        "ocr_layer_overlap": OCR_LAYER_OVERLAP,
        "ocr_image_area_share": ocr_area_share(),
    }
