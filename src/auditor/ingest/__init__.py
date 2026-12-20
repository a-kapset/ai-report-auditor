"""Стадия 1, разбор: страницы PDF, строки, изображения, OCR и кеш.

Точка входа `parse(path)` по сигнатуре раздела 5 `docs/architecture.md`.
Рамки слов и строк заданы в пунктах страницы после поворота, начало
координат слева сверху. Номера строк сквозные по документу.

Шум убирается до сборки результата: штампы электронной подписи,
колонтитулы, символы нулевой ширины, «No» перед номером. Встроенные
изображения крупнее порога вырезаются с pHash.

OCR (модуль `ocr`): страница-скан распознаётся целиком, и её строки OCR
встают в `Page.lines` рядом со строками слоя. У остальных страниц
распознаётся каждое встроенное изображение, строки ложатся в `ImageRef.lines`.
Страница без строк после очистки помечается непрочитанной.
"""

import hashlib
from pathlib import Path

import pymupdf

from auditor.ingest import cache, ocr, params
from auditor.ingest.images import number_images, page_images
from auditor.ingest.lines import build_lines, number_lines
from auditor.ingest.noise import drop_running_heads, fix_numero
from auditor.ingest.pdf import open_pdf, page_words
from auditor.ingest.render import render_page
from auditor.models import Page, ParsedDocument

__all__ = ["parse"]


def _parse_page(
    page: pymupdf.Page, number: int, render_dir: Path, staging: Path, area_share: float
) -> Page:
    """Разбирает одну страницу, рендерит её PNG и вырезки во временный каталог кеша.

    Движок OCR запрашивается, только когда есть что распознавать: документ
    из одного текстового слоя модели не загружает.

    Args:
        page: Страница PyMuPDF.
        number: Номер страницы с 1.
        render_dir: Каталог записи кеша, куда PNG попадёт после переноса.
        staging: Временный каталог, куда PNG пишется сейчас.
        area_share: Порог доли площади изображения для OCR страницы целиком.

    Returns:
        Страница с номерами строк, равными 0, и пустыми идентификаторами
        изображений; их раздают `number_lines` и `number_images`. `readable`
        пересчитывается после удаления колонтитулов.
    """
    name = f"p{number:03d}.png"
    dpi = params.RENDER_DPI
    render_page(page, dpi, staging / name)
    words, has_text = page_words(page)
    lines = build_lines(words, page=number)
    images = page_images(page, number, render_dir, staging)
    share = ocr.largest_image_share(page)
    if ocr.needs_ocr(text=page.get_text(), image_share=share, area_share=area_share):
        found = ocr.read_page(page, number, ocr.engine())
        lines = ocr.merge(lines, found, ocr.layer_boxes(page))
    else:
        for image in images:
            image.lines = ocr.read_image(page, image, ocr.engine())
            for line in image.lines:
                fix_numero(line)
    for line in lines:
        fix_numero(line)
    return Page(
        number=number,
        width=page.rect.width,
        height=page.rect.height,
        rotation=page.rotation,
        render_dpi=dpi,
        render_path=render_dir / name,
        has_text_layer=has_text,
        readable=bool(lines),
        lines=lines,
        images=images,
    )


def parse(path: Path) -> ParsedDocument:
    """Разбирает PDF или берёт готовый результат из кеша.

    Кеш лежит в `CACHE_DIR/ingest/`; ключ зависит от содержимого файла,
    версии модуля и параметров разбора, а не от пути. Поэтому `path`
    в результате всегда равен переданному, даже если запись кеша сделана
    для копии файла в другом месте.

    Args:
        path: Путь к PDF.

    Returns:
        Разобранный документ: страницы с размерами после поворота, PNG,
        строки текстового слоя и OCR со сквозными номерами.

    Raises:
        ValueError: PDF защищён паролем.
    """
    data = path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    directory = cache.entry_dir(sha256)
    cached = cache.load(directory)
    if cached is not None:
        return cached.model_copy(update={"path": path})

    with open_pdf(path) as pdf:
        staging = cache.staging_dir(directory)
        area_share = params.ocr_area_share()
        try:
            pages = [
                _parse_page(page, number, directory, staging, area_share)
                for number, page in enumerate(pdf, start=1)
            ]
            drop_running_heads(pages)
            for parsed in pages:
                parsed.readable = bool(parsed.lines)
            number_lines(pages)
            number_images(sha256[:8], pages)
            doc = ParsedDocument(doc_id=sha256[:8], path=path, sha256=sha256, pages=pages)
            cache.store(doc, staging, directory)
        except BaseException:
            cache.discard(staging)
            raise
    return doc
