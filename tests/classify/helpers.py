"""Помощники тестов классификации: документы из страниц и разметка сегментов."""

from collections.abc import Sequence

from auditor.models import ParsedDocument, Segment
from tests.factories import make_parsed_doc


def doc_of(pages: Sequence[Sequence[str]], name: str = "document.pdf") -> ParsedDocument:
    """Документ с текстовым слоем; строки каждой страницы идут сверху вниз."""
    first, *rest = pages
    return make_parsed_doc(first, name=name, extra_pages=rest)


def blank(doc: ParsedDocument, *numbers: int) -> ParsedDocument:
    """Делает страницы сканом без строк: нет слоя и распознанного текста."""
    pages = [
        page.model_copy(update={"lines": [], "readable": False, "has_text_layer": False})
        if page.number in numbers
        else page
        for page in doc.pages
    ]
    return doc.model_copy(update={"pages": pages})


def layout(segments: Sequence[Segment]) -> list[tuple[str, str | None, int, int]]:
    """Сегменты в виде кортежей (вид, вид первички, первая страница, последняя)."""
    return [(s.kind, s.primary_kind, s.page_from, s.page_to) for s in segments]
