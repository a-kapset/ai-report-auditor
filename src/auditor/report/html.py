"""Страница `report.html` для проверяющего (раздел 7 архитектуры).

Страница открывается двойным щелчком, без сервера и сети: стили и скрипт
фильтров встроены, изображения страниц лежат рядом в `pages/`, внешних ссылок
нет. Сверху два списка: «Замечания» и «Проверить вручную». В каждом списке
замечания сгруппированы по документу места ошибки (первая сторона сравнения
с основанием) в порядке `common.group_order`, внутри документа идут по страницам.

У каждого замечания видно, что с чем сравнивалось, цитаты и где они стоят
(файл и страница), изображения страниц с рамкой вокруг оснований, норма
с редакцией, критичность, уверенность и рекомендация. Фильтры скрывают
замечания по критичности и типу. Внизу перечислены пропущенные проверки
с причиной. Записи режима silent на страницу не попадают.

Текст документов подставляется шаблоном Jinja2 с экранированием, поэтому
разметка из документа не исполняется.
"""

from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, PackageLoader

from auditor.config import Rules
from auditor.models import Compared, Finding, Kit, NormRef, Report
from auditor.report.kinds import KIND_LABEL, document_kinds, kind_rank
from auditor.report.pages import PageImage, page_images

SEVERITY = {"high": "высокая", "medium": "средняя", "low": "низкая"}
SOURCE = {
    "regulation": "регламент",
    "contract": "договор",
    "recommendations": "методические рекомендации",
    # Формулировка заказчика.
    "inconsistency": (
        "противоречие сведений: содержательный и финансовый отчёты не могут противоречить "
        "друг другу и условиям договора"
    ),
}
EDITION = {"old": "старая редакция", "new": "новая редакция"}
BUCKETS = (("findings", "Замечания"), ("manual", "Проверить вручную"))
NOT_FOUND = "не найдено"
NO_PLACE = "Без места в документах"


@dataclass(frozen=True)
class SideView:
    """Сторона сравнения в том виде, в каком её показывает страница."""

    label: str
    value: str
    quote: str
    place: str


@dataclass(frozen=True)
class FindingView:
    """Замечание в том виде, в каком его показывает страница."""

    id: str
    check_id: str
    type: str
    severity: str
    severity_label: str
    confidence: str
    message: str
    recommendation: str
    norm: str
    sides: list[SideView]
    images: list[PageImage]


@dataclass(frozen=True)
class GroupView:
    """Замечания одного документа внутри списка; `doc` это имя файла, пусто без места."""

    doc: str
    title: str
    items: list[FindingView]


@dataclass(frozen=True)
class BucketView:
    """Один список страницы: «Замечания» или «Проверить вручную»."""

    key: str
    title: str
    count: int
    groups: list[GroupView]


def write_report_html(report: Report, kit: Kit, path: Path, rules: Rules) -> None:
    """Пишет страницу отчёта и изображения страниц в папку рядом с ней.

    Args:
        report: Отчёт прогона; выводятся оба списка `findings`, записи `silent` не выводятся.
        kit: Комплект: имена файлов, виды документов и PNG страниц.
        path: Путь к `report.html`; изображения пишутся в `pages/` рядом.
        rules: Настройки прогона; порядок групп берётся из `common.group_order`.
    """
    files = {doc.doc_id: doc.path.name for doc in kit.documents}
    kinds = document_kinds(kit)
    order = rules.common.group_order
    buckets = []
    for key, title in BUCKETS:
        chosen = [finding for finding in report.findings if _bucket(finding) == key]
        groups: dict[str | None, list[tuple[int, FindingView]]] = {}
        for finding in chosen:
            doc_id, page = _place(finding)
            view = _finding_view(finding, files, page_images(kit, finding, path.parent))
            groups.setdefault(doc_id, []).append((page, view))
        ordered = sorted(
            groups.items(),
            key=lambda item: (
                item[0] is None,
                kind_rank(kinds.get(item[0] or "", "other"), order),
                files.get(item[0] or "", ""),
            ),
        )
        group_views = [
            _group_view(
                doc_id, files, kinds, [view for _, view in sorted(items, key=lambda x: x[0])]
            )
            for doc_id, items in ordered
        ]
        buckets.append(BucketView(key, title, len(chosen), group_views))
    shown = [finding for finding in report.findings if finding.type]
    environment = Environment(loader=PackageLoader("auditor.report", "templates"), autoescape=True)
    html = environment.get_template("report.html.j2").render(
        kit_id=report.kit_id,
        created=report.created_at.strftime("%d.%m.%Y %H:%M UTC"),
        model=report.model,
        buckets=buckets,
        skipped=report.skipped,
        severities=list(SEVERITY.items()),
        types=sorted({finding.type for finding in shown if finding.type is not None}),
    )
    path.write_text(html, encoding="utf-8")


def _bucket(finding: Finding) -> str:
    """Возвращает список замечания; без заполненного поля запись идёт во «вручную»."""
    return finding.bucket or "manual"


def _place(finding: Finding) -> tuple[str | None, int]:
    """Возвращает место ошибки: первую сторону сравнения с основанием.

    Args:
        finding: Замечание.

    Returns:
        `doc_id` и страница; `(None, 0)`, если ни у одной стороны нет основания.
    """
    for side in finding.compared:
        if side.evidence is not None:
            return side.evidence.doc_id, side.evidence.page
    return None, 0


def _group_view(
    doc_id: str | None, files: dict[str, str], kinds: dict[str, str], items: list[FindingView]
) -> GroupView:
    """Готовит группу замечаний одного документа.

    Args:
        doc_id: Документ группы или `None` для замечаний без места.
        files: Имена файлов по `doc_id`.
        kinds: Виды документов по `doc_id`.
        items: Замечания группы по порядку страниц.

    Returns:
        Группа с заголовком вида «act.pdf, акт».
    """
    if doc_id is None:
        return GroupView(doc="", title=NO_PLACE, items=items)
    file = files.get(doc_id, doc_id)
    return GroupView(
        doc=file, title=f"{file}, {KIND_LABEL[kinds.get(doc_id, 'other')]}", items=items
    )


def _finding_view(finding: Finding, files: dict[str, str], images: list[PageImage]) -> FindingView:
    """Готовит замечание к выводу.

    Args:
        finding: Замечание из отчёта.
        files: Имена файлов по `doc_id`.
        images: Изображения страниц с рамками этого замечания.

    Returns:
        Замечание с подписями на русском и местами оснований.
    """
    return FindingView(
        id=finding.id,
        check_id=finding.check_id,
        type=finding.type or "",
        severity=finding.severity or "",
        severity_label=SEVERITY.get(finding.severity or "", "не указана"),
        confidence=f"{round(finding.confidence * 100)} %",  # неразрывный пробел перед %
        message=finding.message,
        recommendation=finding.recommendation,
        norm=_norm_text(finding.norm),
        sides=[_side_view(side, files) for side in finding.compared],
        images=images,
    )


def _side_view(side: Compared, files: dict[str, str]) -> SideView:
    """Готовит сторону сравнения к выводу.

    Args:
        side: Сторона сравнения.
        files: Имена файлов по `doc_id`.

    Returns:
        Сторона с «не найдено» вместо пустого значения и местом вида «act.pdf, с. 1».
    """
    evidence = side.evidence
    place = ""
    if evidence is not None:
        place = f"{files.get(evidence.doc_id, evidence.doc_id)}, с. {evidence.page}"
    return SideView(
        label=side.label,
        value=side.value if side.value is not None else NOT_FOUND,
        quote=evidence.quote if evidence is not None else "",
        place=place,
    )


def _norm_text(norm: NormRef | None) -> str:
    """Записывает основание замечания одной строкой.

    Args:
        norm: Норма из реестра или `None`.

    Returns:
        Строка вида «регламент, п. 5.9, новая редакция: «цитата»».
    """
    if norm is None:
        return "не указано"
    parts = [SOURCE[norm.source]]
    if norm.ref:
        parts.append(norm.ref)
    if norm.edition:
        parts.append(EDITION[norm.edition])
    text = ", ".join(parts)
    return f"{text}: «{norm.quote}»" if norm.quote else text
