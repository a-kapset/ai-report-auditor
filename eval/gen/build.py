"""Сборка комплекта в папку: PDF документов и эталон внесённых правок."""

from pathlib import Path
from typing import Any

import pymupdf
import yaml

from eval.gen.documents import (
    act_pdf,
    content_report_pdf,
    contract_pdf,
    fin_report_pdf,
    invoice_pdf,
)
from eval.gen.render import save
from eval.gen.spec import KitSpec

OUTPUTS = (
    "contract.pdf",
    "act.pdf",
    "invoice.pdf",
    "content_report.pdf",
    "fin_report.pdf",
    "gold.yaml",
)
"""Файлы, которые генератор пишет в папку комплекта."""

DOC_FILES = {
    "акт": "act.pdf",
    "счёт": "invoice.pdf",
    "со": "content_report.pdf",
    "фо": "fin_report.pdf",
}
"""Файл документа по значению поля `doc` эталона."""


def build_kit(kit: KitSpec, out_dir: Path) -> list[Path]:
    """Собирает комплект в папку.

    Перед сборкой из папки удаляются файлы генератора от прошлой сборки,
    другие файлы не трогаются. Так удалённый правкой счёт не остаётся
    в папке от предыдущего прогона.

    Args:
        kit: Описание комплекта.
        out_dir: Папка комплекта; создаётся, если её нет.

    Returns:
        Пути записанных файлов: PDF документов и `gold.yaml`.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in OUTPUTS:
        (out_dir / name).unlink(missing_ok=True)

    documents = [("contract.pdf", "Договор", contract_pdf(kit)), ("act.pdf", "Акт", act_pdf(kit))]
    if kit.invoice is not None:
        documents.append(("invoice.pdf", "Счёт", invoice_pdf(kit, kit.invoice)))
    documents.append(("content_report.pdf", "Содержательный отчёт", content_report_pdf(kit)))
    documents.append(("fin_report.pdf", "Финансовый отчёт", fin_report_pdf(kit)))

    records = _gold_records(kit, {name: doc for name, _, doc in documents})

    written = []
    for name, title, doc in documents:
        path = out_dir / name
        save(doc, path, title)
        written.append(path)

    gold = out_dir / "gold.yaml"
    text = yaml.safe_dump(records, allow_unicode=True, sort_keys=False, width=1000)
    gold.write_text(text, encoding="utf-8")
    written.append(gold)
    return written


def _gold_records(kit: KitSpec, docs: dict[str, pymupdf.Document]) -> list[dict[str, Any]]:
    """Записывает эталон комплекта в формате эталона замечаний 2.1.

    Номер записи строится из имени комплекта и порядкового номера. Страница
    берётся та, на которой в собранном документе стоит метка записи.

    Args:
        kit: Описание комплекта.
        docs: Собранные документы по имени файла.

    Returns:
        Записи с полями `id`, `kit`, `doc`, `page`, `type`, `channel`, `basis`,
        `text`, `core`, `check_id` в этом порядке.

    Raises:
        ValueError: Документа записи нет в комплекте или метка в нём не найдена.
    """
    records = []
    for number, record in enumerate(kit.gold, start=1):
        doc = docs.get(DOC_FILES.get(record.doc, ""))
        if doc is None:
            raise ValueError(f"{kit.name}: документа «{record.doc}» для записи эталона нет.")
        records.append(
            {
                "id": f"{kit.name}-{number}",
                "kit": kit.name,
                "doc": record.doc,
                "page": _page_with(doc, record.anchor, kit.name),
                "type": record.type,
                "channel": record.channel,
                "basis": record.basis,
                "text": record.text,
                "core": record.core,
                "check_id": record.check_id,
            }
        )
    return records


def _page_with(doc: pymupdf.Document, anchor: str, kit_name: str) -> int:
    """Находит первую страницу, на которой стоит текст метки.

    Переносы строк и повторные пробелы в тексте страницы не мешают поиску.

    Args:
        doc: Собранный документ.
        anchor: Текст метки.
        kit_name: Имя комплекта для сообщения об ошибке.

    Returns:
        Номер страницы, считая с 1.

    Raises:
        ValueError: Метки нет ни на одной странице.
    """
    for page in doc:
        if anchor in " ".join(page.get_text().split()):
            return page.number + 1
    raise ValueError(f"{kit_name}: метка «{anchor}» не найдена в документе.")
