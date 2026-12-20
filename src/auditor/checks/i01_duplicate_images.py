"""I01: одинаковые изображения в отчёте."""

import re
from difflib import SequenceMatcher

from auditor.checks.registry import check
from auditor.config import RuleParams
from auditor.models import Compared, Evidence, Figure, Finding, ImageRef, Kit

_CHECK_ID = "I01_duplicate_images"
_DEFAULT_PHASH_DISTANCE = 6
_DEFAULT_TEXT_RATIO = 0.9
_NUMBER = re.compile(r"\d+")


@check(id=_CHECK_ID, type="I", needs=["figures"])
def duplicate_images(kit: Kit, params: RuleParams) -> list[Finding]:
    """Находит повторы изображений отчёта.

    Изображения одинаковы, если близки и перцептивные хеши, и распознанный
    текст: скриншоты одной системы за разные месяцы выглядят почти одинаково,
    поэтому одного хеша мало. Текст близок, если совпадают все числа в нём и
    похожесть строк не ниже порога. Сравниваются вырезки (`ImageRef`), а не
    `Figure`: несколько `Figure` одной вырезки скана повтором не считаются.
    Каждый повтор сравнивается с первым таким изображением по порядку `Figure`.

    Args:
        kit: Комплект с изображениями и разобранными документами.
        params: `phash_distance` задаёт наибольшее число различных битов
            хеша, `text_ratio` наименьшую похожесть текста.

    Returns:
        По записи на каждый повтор: первым идёт повтор, вторым первое изображение.
    """
    distance = int(params.get("phash_distance", _DEFAULT_PHASH_DISTANCE))
    ratio = float(params.get("text_ratio", _DEFAULT_TEXT_RATIO))
    images = {
        image.id: (doc.doc_id, image)
        for doc in kit.documents
        for page in doc.pages
        for image in page.images
    }
    originals: list[tuple[Figure, str, ImageRef]] = []
    seen: set[str] = set()
    findings = []
    for figure in kit.figures:
        if figure.image_id in seen or figure.image_id not in images:
            continue
        seen.add(figure.image_id)
        doc_id, image = images[figure.image_id]
        match = next(
            (
                original
                for original in originals
                if _same(image, original[2], distance=distance, ratio=ratio)
            ),
            None,
        )
        if match is None:
            originals.append((figure, doc_id, image))
            continue
        first_figure, first_doc, first_image = match
        findings.append(
            Finding(
                check_id=_CHECK_ID,
                message=(
                    f"Изображение на с. {image.page} повторяет изображение на "
                    f"с. {first_image.page}: совпадают перцептивный хеш и распознанный текст."
                ),
                confidence=1.0,
                compared=[
                    _side("Изображение", figure, doc_id, image),
                    _side("Такое же изображение", first_figure, first_doc, first_image),
                ],
            )
        )
    return findings


def _same(left: ImageRef, right: ImageRef, *, distance: int, ratio: float) -> bool:
    """Сравнивает две вырезки по хешу и тексту.

    Args:
        left: Первая вырезка.
        right: Вторая вырезка.
        distance: Наибольшее число различных битов хеша.
        ratio: Наименьшая похожесть текста.

    Returns:
        `True`, если вырезки считаются одним изображением. Хеши разной длины
        или не в шестнадцатеричной записи не сравниваются.
    """
    if len(left.phash) != len(right.phash):
        return False
    try:
        bits = bin(int(left.phash, 16) ^ int(right.phash, 16)).count("1")
    except ValueError:
        return False
    if bits > distance:
        return False
    left_text, right_text = _text(left), _text(right)
    if _NUMBER.findall(left_text) != _NUMBER.findall(right_text):
        return False
    return SequenceMatcher(None, left_text, right_text).ratio() >= ratio


def _text(image: ImageRef) -> str:
    """Распознанный текст вырезки без регистра и лишних пробелов."""
    return " ".join(" ".join(line.text for line in image.lines).lower().split())


def _side(label: str, figure: Figure, doc_id: str, image: ImageRef) -> Compared:
    """Строит сторону сравнения на всё изображение.

    Args:
        label: Подпись стороны.
        figure: Первое изображение отчёта на этой вырезке.
        doc_id: Документ вырезки.
        image: Вырезка.

    Returns:
        Сторона с рамкой изображения; цитата и значение это первая строка
        распознанного текста, у изображения без текста значение «без текста».
    """
    quote = image.lines[0].text if image.lines else ""
    evidence = Evidence(
        doc_id=doc_id,
        page=image.page,
        quote=quote,
        bbox=image.bbox,
        channel="ocr",
        line_ids=[line.id for line in image.lines],
    )
    return Compared(
        label=f"{label}, с. {image.page}",
        value=quote or "без текста",
        evidence=evidence,
        entity_id=figure.id,
    )
