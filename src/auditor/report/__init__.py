"""Стадия 6: файлы отчёта для проверяющего.

`write` вызывает конвейер после проверок. Функция пишет `findings.csv`,
страницу для проверяющего `report.html` с изображениями страниц в `pages/`
(`html.py`, `pages.py`) и страницу извлечённого `extracted.html`
(`extracted.py`). `findings.json` и `kit.json` пишет конвейер
(`auditor.pipeline`): в `findings.json` должно попасть и время этой стадии.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from auditor.report.extracted import write_extracted_html
from auditor.report.html import write_report_html
from auditor.report.machine import write_findings_csv

if TYPE_CHECKING:
    from pathlib import Path

    from auditor.config import Rules
    from auditor.models import Kit, Report


def write(report: Report, kit: Kit, out_dir: Path, rules: Rules) -> None:
    """Пишет файлы отчёта в папку комплекта.

    Args:
        report: Отчёт прогона. Время стадии отчёта в нём ещё не записано.
        kit: Комплект со связями: из него берутся имена файлов и страницы.
        out_dir: Папка комплекта `<out>/<kit_id>/`, она уже создана.
        rules: Настройки прогона; порядок групп по документам берётся из `common.group_order`.
    """
    write_findings_csv(report, kit, out_dir / "findings.csv")
    write_report_html(report, kit, out_dir / "report.html", rules)
    write_extracted_html(kit, out_dir / "extracted.html", rules)
