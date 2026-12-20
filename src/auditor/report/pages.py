"""Изображения страниц с рамкой вокруг оснований замечания.

Рамки рисуются на копиях PNG из кеша разбора и кладутся в `<out>/<kit_id>/pages/`;
HTML ссылается на них относительными путями, поэтому папку можно перенести
целиком. PNG страницы отрендерен при `Page.render_dpi` в видимых координатах
страницы, поэтому пиксель равен пункту рамки, умноженному на `render_dpi / 72`.
Исходный PNG в кеше не меняется.

Если PNG страницы недоступен (отчёт собирается из чужого `kit.json` без кеша),
изображения нет, и замечание выводится без него.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from auditor.models import BBox, Evidence, Finding, Kit, ParsedDocument

FRAME_COLOR = (0.85, 0.1, 0.1)
"""Цвет рамки: красный."""

FRAME_WIDTH = 3
"""Толщина рамки в пикселях."""

FRAME_MARGIN = 3
"""Отступ рамки от основания в пикселях, чтобы линия не закрывала текст."""


@dataclass(frozen=True)
class PageImage:
    """Изображение страницы для одного замечания: путь относительно папки отчёта и подпись."""

    src: str
    file: str
    page: int


def page_images(kit: Kit, finding: Finding, out_dir: Path) -> list[PageImage]:
    """Рисует страницы с рамками вокруг оснований одного замечания.

    На каждую страницу, где стоит хотя бы одно основание замечания,
    приходится одно изображение со всеми рамками этого замечания на ней.
    Рамкой служит `Evidence.bbox`, а без неё рамки строк из `line_ids`.

    Args:
        kit: Комплект с разобранными документами и путями PNG.
        finding: Замечание.
        out_dir: Папка комплекта; изображения пишутся в её подпапку `pages/`.

    Returns:
        Изображения в порядке сторон сравнения; страницы без PNG пропускаются.
    """
    documents = {doc.doc_id: doc for doc in kit.documents}
    places: dict[tuple[str, int], list[BBox]] = {}
    for side in finding.compared:
        evidence = side.evidence
        if evidence is None or evidence.doc_id not in documents:
            continue
        boxes = places.setdefault((evidence.doc_id, evidence.page), [])
        boxes.extend(_boxes(evidence, documents[evidence.doc_id]))

    images = []
    for (doc_id, number), boxes in places.items():
        document = documents[doc_id]
        page = next((p for p in document.pages if p.number == number), None)
        if page is None or not Path(page.render_path).is_file():
            continue
        name = f"{_safe(finding.id)}-{doc_id}-p{number:03d}.png"
        target = out_dir / "pages" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        _draw(Path(page.render_path), boxes, page.render_dpi, target)
        images.append(PageImage(src=f"pages/{name}", file=document.path.name, page=number))
    return images


def _boxes(evidence: Evidence, document: ParsedDocument) -> list[BBox]:
    """Возвращает рамки основания.

    Args:
        evidence: Основание.
        document: Документ основания.

    Returns:
        Рамку основания или рамки его строк; пустой список, если нет ни того, ни другого.
    """
    if evidence.bbox is not None:
        return [evidence.bbox]
    wanted = set(evidence.line_ids)
    lines = [
        line
        for page in document.pages
        if page.number == evidence.page
        for line in [*page.lines, *(inner for image in page.images for inner in image.lines)]
        if line.id in wanted
    ]
    return [line.bbox for line in lines]


def _draw(source: Path, boxes: list[BBox], dpi: int, target: Path) -> None:
    """Рисует рамки на копии PNG страницы.

    Args:
        source: PNG страницы из кеша.
        boxes: Рамки в пунктах страницы.
        dpi: Разрешение, при котором отрендерен PNG.
        target: Куда записать копию с рамками.
    """
    pixmap = pymupdf.Pixmap(str(source))
    canvas = pymupdf.open()
    page = canvas.new_page(width=pixmap.width, height=pixmap.height)
    page.insert_image(page.rect, pixmap=pixmap)
    scale = dpi / 72
    for box in boxes:
        rect = pymupdf.Rect(
            box.x0 * scale - FRAME_MARGIN,
            box.y0 * scale - FRAME_MARGIN,
            box.x1 * scale + FRAME_MARGIN,
            box.y1 * scale + FRAME_MARGIN,
        )
        page.draw_rect(rect, color=FRAME_COLOR, width=FRAME_WIDTH)
    page.get_pixmap(dpi=72, alpha=False).save(target)


def _safe(text: str) -> str:
    """Делает из идентификатора замечания часть имени файла.

    Args:
        text: Идентификатор вида `B01_totals:3f9a1c2e0b7d`.

    Returns:
        Строка из латинских букв, цифр, «_» и «-».
    """
    return re.sub(r"[^A-Za-z0-9_-]", "_", text) or "finding"
