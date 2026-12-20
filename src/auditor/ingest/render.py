"""Рендер страницы в PNG для отчёта и проверки рамок."""

from pathlib import Path

import pymupdf


def render_page(page: pymupdf.Page, dpi: int, path: Path) -> None:
    """Сохраняет страницу в PNG в том виде, как её видит читатель.

    PyMuPDF рендерит страницу с учётом флага поворота, поэтому пиксель
    (x, y) соответствует точке (x, y) · 72 / dpi в видимых координатах
    страницы, в тех же, что и рамки слов.

    Args:
        page: Страница PyMuPDF.
        dpi: Разрешение рендера.
        path: Куда записать PNG; каталог должен существовать.
    """
    page.get_pixmap(dpi=dpi, alpha=False).save(path)
