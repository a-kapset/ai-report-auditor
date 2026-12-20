"""Оболочка Streamlit для проверяющего: загрузить комплект, запустить, открыть замечание.

Запуск: `uv run python -m auditor.ui`. Комплект можно передать папкой с PDF,
архивом ZIP, отдельными PDF или путём к папке на сервере (в Docker это папка
`data/`). Для разработки есть прогон по готовому `kit.json`. Во время прогона
видно, какая стадия идёт и сколько она заняла. После прогона страница
показывает итоги, оба списка замечаний со сравниваемыми значениями
и изображениями страниц, пропущенные проверки и файлы отчёта для скачивания.

Результат пишется в каталог из переменной `AUDITOR_OUT` (по умолчанию `out`),
загруженные файлы в его подпапку `uploads/`.
"""

import os
import traceback
import uuid
from pathlib import Path

import streamlit as st

from auditor.models import Finding, Report
from auditor.ui.runner import (
    STAGE_LABELS,
    StageEvent,
    finding_images,
    load_result,
    result_files,
    run_audit,
    save_uploads,
)

OUT = Path(os.environ.get("AUDITOR_OUT", "out"))
SEVERITY = {"high": "высокая", "medium": "средняя", "low": "низкая"}
BUCKETS = (("findings", "Замечания"), ("manual", "Проверить вручную"))


def main() -> None:
    """Рисует страницу: загрузка, запуск с ходом по стадиям, результат."""
    st.set_page_config(page_title="AI-аудитор отчётности", layout="wide")
    st.title("AI-аудитор отчётности")
    st.caption(
        "Загрузите комплект: договор с ТЗ и калькуляцией и отчётный пакет подрядчика. "
        "Система найдёт расхождения и покажет, на каком фрагменте документа основано каждое."
    )

    st.header("1. Комплект")
    folder, archive, pdfs, server, dev = st.tabs(
        ["Папка с PDF", "Архив ZIP", "Отдельные PDF", "Папка на сервере", "Готовый kit.json"]
    )
    with folder:
        folder_files = st.file_uploader(
            "Выберите папку комплекта", accept_multiple_files="directory", key="folder"
        )
    with archive:
        zip_file = st.file_uploader("Выберите архив комплекта", type=["zip"], key="zip")
    with pdfs:
        pdf_files = st.file_uploader(
            "Выберите PDF комплекта", type=["pdf"], accept_multiple_files=True, key="pdfs"
        )
    with server:
        server_dir = st.text_input(
            "Путь к папке комплекта на сервере", key="server_dir", placeholder="data/synthetic/…"
        )
    with dev:
        st.caption("Для разработки: проверки и отчёт по готовому комплекту, без разбора и модели.")
        kit_json = st.text_input("Путь к kit.json", key="kit_json")
        rules = st.text_input("Файл настроек, если не rules/rules.yaml", key="rules")

    uploads = [(f.name, f.getvalue()) for f in [*(folder_files or []), *(pdf_files or [])]]
    if zip_file is not None:
        uploads.append((zip_file.name, zip_file.getvalue()))

    if st.button("Проверить комплект", key="run", type="primary"):
        _run(uploads, server_dir.strip(), kit_json.strip(), rules.strip())

    kit_id = st.session_state.get("kit_id")
    if kit_id and (OUT / kit_id / "findings.json").is_file():
        _show_result(kit_id)


def _run(uploads: list[tuple[str, bytes]], server_dir: str, kit_json: str, rules: str) -> None:
    """Запускает прогон по первому заданному источнику и показывает ход по стадиям.

    Порядок источников: готовый `kit.json`, загруженные файлы, папка на сервере.

    Args:
        uploads: Загруженные файлы: имя и содержимое.
        server_dir: Путь к папке на сервере или пустая строка.
        kit_json: Путь к готовому `kit.json` или пустая строка.
        rules: Путь к файлу настроек или пустая строка.
    """
    if not (kit_json or uploads or server_dir):
        st.warning("Сначала загрузите комплект: папку с PDF, архив или отдельные PDF.")
        return
    kit_dir: Path | None = None
    if not kit_json:
        kit_dir = (
            save_uploads(uploads, OUT / "uploads" / uuid.uuid4().hex[:8])
            if uploads
            else Path(server_dir)
        )

    with st.status("Идёт проверка комплекта", expanded=True) as status:

        def on_stage(event: StageEvent) -> None:
            label = STAGE_LABELS.get(event.stage, event.stage)
            if event.kind == "start":
                status.write(f"{label}…")
            else:
                status.write(f"{label}: готово за {event.seconds or 0:.1f} с")

        try:
            report = run_audit(
                kit_dir=kit_dir,
                kit_json=Path(kit_json) if kit_json else None,
                out_dir=OUT,
                rules_path=Path(rules) if rules else None,
                on_stage=on_stage,
            )
        except Exception as error:  # любая ошибка прогона показывается человеку, а не трассировкой
            status.update(label="Проверка остановлена", state="error")
            st.error(f"Проверка не выполнена: {error}")
            with st.expander("Подробности для разработчика"):
                st.code(traceback.format_exc())
            st.session_state.pop("kit_id", None)
            return
        status.update(label="Проверка завершена", state="complete", expanded=False)
    st.session_state["kit_id"] = report.kit_id


def _show_result(kit_id: str) -> None:
    """Показывает итоги прогона, замечания, пропуски и файлы отчёта.

    Args:
        kit_id: Идентификатор комплекта в каталоге вывода.
    """
    report, kit = load_result(OUT, kit_id)
    files = {doc.doc_id: doc.path.name for doc in kit.documents}
    st.header("2. Результат")
    columns = st.columns(4)
    columns[0].metric("Замечаний", _count(report, "findings"))
    columns[1].metric("Проверить вручную", _count(report, "manual"))
    columns[2].metric("Пропущено проверок", len(report.skipped))
    columns[3].metric("Время, с", f"{sum(report.timings.values()):.1f}")

    tabs = st.tabs([title for _, title in BUCKETS] + ["Пропущенные проверки", "Файлы"])
    for tab, (key, _) in zip(tabs, BUCKETS, strict=False):
        with tab:
            chosen = [f for f in report.findings if (f.bucket or "manual") == key]
            if not chosen:
                st.write("Записей нет.")
            for finding in chosen:
                _show_finding(finding, files, kit_id)
    with tabs[2]:
        if not report.skipped:
            st.write("Все проверки выполнены.")
        for skipped in report.skipped:
            st.write(f"{skipped.check_id}: {skipped.reason}")
    with tabs[3]:
        st.write("Папка с результатом:")
        st.code(str(OUT / kit_id))
        for path in result_files(OUT, kit_id):
            st.download_button(
                f"Скачать {path.name}",
                data=path.read_bytes(),
                file_name=path.name,
                key=f"dl-{path.name}",
            )


def _show_finding(finding: Finding, files: dict[str, str], kit_id: str) -> None:
    """Показывает одно замечание: что с чем сравнивалось, норму и страницы с рамками.

    Args:
        finding: Замечание.
        files: Имена файлов по `doc_id`.
        kit_id: Идентификатор комплекта.
    """
    severity = SEVERITY.get(finding.severity or "", "не указана")
    with st.expander(f"{finding.message} (критичность: {severity})"):
        st.caption(
            f"Тип {finding.type}, проверка {finding.check_id}. "
            f"Уверенность: {round(finding.confidence * 100)} %."
        )
        rows = []
        for side in finding.compared:
            evidence = side.evidence
            place = (
                f"{files.get(evidence.doc_id, evidence.doc_id)}, с. {evidence.page}"
                if evidence
                else ""
            )
            rows.append(
                {
                    "Что сравнивается": side.label,
                    "Значение": side.value if side.value is not None else "не найдено",
                    "Цитата": evidence.quote if evidence else "",
                    "Где": place,
                }
            )
        st.table(rows)
        if finding.norm is not None and finding.norm.ref:
            st.write(
                f"Основание: {finding.norm.ref}"
                + (f", «{finding.norm.quote}»" if finding.norm.quote else "")
            )
        if finding.recommendation:
            st.write(f"Рекомендация: {finding.recommendation}")
        for image in finding_images(OUT, kit_id, finding.id):
            st.image(str(image), caption="Место выделено рамкой")


def _count(report: Report, bucket: str) -> int:
    """Считает записи одного списка отчёта."""
    return sum(1 for finding in report.findings if (finding.bucket or "manual") == bucket)


main()
