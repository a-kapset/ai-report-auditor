"""Машинный вывод прогона: `findings.json`, `kit.json` и `findings.csv`.

Файлы читают оценка (задача 7.1), интерфейс и внешние системы. JSON пишется
схемами `Report` и `Kit` из `auditor.models`, поэтому читается обратно без потерь:
суммы в `Decimal` pydantic сохраняет строками, а не числами с плавающей точкой.
"""

import csv
from pathlib import Path

from auditor.models import Evidence, Finding, Kit, Report

CSV_COLUMNS = (
    "id",
    "bucket",
    "severity",
    "type",
    "check_id",
    "file",
    "page",
    "message",
    "compared",
    "norm_source",
    "norm_ref",
    "norm_edition",
    "confidence",
    "recommendation",
)
"""Колонки `findings.csv` в порядке вывода."""

NOT_FOUND = "не найдено"
"""Значение стороны сравнения, у которой `value` пусто."""


def write_findings_json(report: Report, path: Path) -> None:
    """Записывает отчёт целиком, вместе со списками `silent` и `skipped`.

    Args:
        report: Отчёт прогона.
        path: Путь к файлу `findings.json`.
    """
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")


def write_kit_json(kit: Kit, path: Path) -> None:
    """Записывает комплект целиком, вместе с разобранными документами и связями.

    Из этого файла конвейер можно запустить заново ключом `--kit-json`.

    Args:
        kit: Комплект после сопоставления.
        path: Путь к файлу `kit.json`.
    """
    path.write_text(kit.model_dump_json(indent=2), encoding="utf-8")


def write_findings_csv(report: Report, kit: Kit, path: Path) -> None:
    """Записывает по строке на замечание из обоих списков отчёта.

    Записи режима `silent` в файл не попадают. Файл пишется в UTF-8 с BOM
    и разделителем «;»: так его открывает русский Excel без мастера импорта.
    Место замечания берётся из первой стороны сравнения, у которой есть основание.

    Args:
        report: Отчёт прогона.
        kit: Комплект; из него берутся имена файлов по `doc_id`.
        path: Путь к файлу `findings.csv`.
    """
    files = {doc.doc_id: doc.path.name for doc in kit.documents}
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS, delimiter=";")
        writer.writeheader()
        for finding in report.findings:
            writer.writerow(_csv_row(finding, files))


def _csv_row(finding: Finding, files: dict[str, str]) -> dict[str, str]:
    """Собирает строку CSV для одного замечания.

    Args:
        finding: Замечание из отчёта.
        files: Имена файлов по `doc_id`.

    Returns:
        Значения колонок `CSV_COLUMNS`. Пустые поля замечания дают пустые строки.
    """
    place = next((side.evidence for side in finding.compared if side.evidence), None)
    norm = finding.norm
    return {
        "id": finding.id,
        "bucket": finding.bucket or "",
        "severity": finding.severity or "",
        "type": finding.type or "",
        "check_id": finding.check_id,
        "file": _file_name(place, files),
        "page": str(place.page) if place else "",
        "message": finding.message,
        "compared": " | ".join(
            _side_text(side.label, side.value, side.evidence, files) for side in finding.compared
        ),
        "norm_source": norm.source if norm else "",
        "norm_ref": (norm.ref or "") if norm else "",
        "norm_edition": (norm.edition or "") if norm else "",
        "confidence": str(finding.confidence),
        "recommendation": finding.recommendation,
    }


def _side_text(
    label: str, value: str | None, evidence: Evidence | None, files: dict[str, str]
) -> str:
    """Записывает одну сторону сравнения строкой «метка: значение (файл, с. N)».

    Args:
        label: Что сравнивается, например «Сумма в акте».
        value: Значение; `None` записывается как «не найдено».
        evidence: Основание; без него файл и страница не пишутся.
        files: Имена файлов по `doc_id`.

    Returns:
        Текст стороны сравнения для колонки `compared`.
    """
    text = f"{label}: {value if value is not None else NOT_FOUND}"
    if evidence is None:
        return text
    return f"{text} ({_file_name(evidence, files)}, с. {evidence.page})"


def _file_name(evidence: Evidence | None, files: dict[str, str]) -> str:
    """Возвращает имя файла основания.

    Args:
        evidence: Основание или `None`.
        files: Имена файлов по `doc_id`.

    Returns:
        Имя файла; `doc_id`, если документа нет в комплекте; пустая строка без основания.
    """
    if evidence is None:
        return ""
    return files.get(evidence.doc_id, evidence.doc_id)
