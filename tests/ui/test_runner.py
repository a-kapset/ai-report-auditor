import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pymupdf

from auditor.config import CommonConfig, Rules
from auditor.models import BBox, Compared, Evidence, Finding, NormRef, Report
from auditor.report import write as write_report
from auditor.report.pages import page_images
from auditor.ui.runner import (
    StageEvent,
    extract_zip,
    finding_images,
    result_files,
    run_audit,
    save_uploads,
)
from tests.factories import make_kit

FIXTURES = Path(__file__).parents[1] / "fixtures"


def archive(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, data in entries.items():
            zipped.writestr(name, data)
    return buffer.getvalue()


def files_under(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


# --- Загрузка комплекта ---


def test_archive_extracted_with_nested_folders(tmp_path):
    """Архив распаковывается с вложенными папками."""
    data = archive({"act.pdf": b"1", "contract/tz.pdf": b"2"})

    extract_zip(data, tmp_path / "kit")

    assert files_under(tmp_path / "kit") == {"act.pdf", "contract/tz.pdf"}


def test_archive_does_not_write_outside_kit_folder(tmp_path):
    """Архив не пишет за пределы папки комплекта."""
    data = archive({"../evil.pdf": b"x", "/abs.pdf": b"x", "ok.pdf": b"1"})

    extract_zip(data, tmp_path / "kit")

    assert files_under(tmp_path / "kit") == {"ok.pdf"}
    assert not (tmp_path / "evil.pdf").exists()


def test_uploaded_files_and_folders_saved_inside_kit_folder(tmp_path):
    """Загруженные файлы и папки сохраняются внутри папки комплекта."""
    uploads = [("kit/act.pdf", b"1"), ("kit/sub/fin.pdf", b"2"), ("../../evil.pdf", b"x")]

    kit_dir = save_uploads(uploads, tmp_path / "upload")

    assert files_under(kit_dir) == {"kit/act.pdf", "kit/sub/fin.pdf", "evil.pdf"}
    assert not (tmp_path / "evil.pdf").exists()


def test_uploaded_archive_extracted(tmp_path):
    """Загруженный архив распаковывается."""
    kit_dir = save_uploads([("kit.zip", archive({"act.pdf": b"1"}))], tmp_path / "upload")

    assert files_under(kit_dir) == {"act.pdf"}


# --- Запуск и ход по стадиям ---


def test_stage_progress_arrives_in_order(tmp_path):
    """Ход по стадиям приходит по порядку."""
    events: list[StageEvent] = []

    report = run_audit(
        kit_json=FIXTURES / "kit_err.json",
        rules_path=FIXTURES / "rules_on.yaml",
        out_dir=tmp_path / "out",
        on_stage=events.append,
    )

    assert [(event.stage, event.kind) for event in events] == [
        ("checks", "start"),
        ("checks", "end"),
        ("report", "start"),
        ("report", "end"),
    ]
    assert all(event.seconds is not None for event in events if event.kind == "end")
    assert len(report.findings) == 1


def test_report_files_listed_in_order(tmp_path):
    """Файлы отчёта перечислены по порядку."""
    report = run_audit(kit_json=FIXTURES / "kit_min.json", out_dir=tmp_path / "out")

    names = [path.name for path in result_files(tmp_path / "out", report.kit_id)]

    assert names == ["report.html", "extracted.html", "findings.csv", "findings.json", "kit.json"]


# --- Изображения замечания ---


def test_finding_images_found_by_its_id(tmp_path):
    """Изображения замечания находятся по его id."""
    png = tmp_path / "p001.png"
    pymupdf.open().new_page(width=595, height=842).get_pixmap(dpi=72).save(png)
    kit = make_kit()
    act_id = next(h for h in kit.headers if h.kind == "act").doc_id
    documents = [
        doc.model_copy(update={"pages": [doc.pages[0].model_copy(update={"render_path": png})]})
        if doc.doc_id == act_id
        else doc
        for doc in kit.documents
    ]
    kit = kit.model_copy(update={"documents": documents})
    evidence = Evidence(
        doc_id=act_id, page=1, quote="Итого", channel="text", bbox=BBox(x0=10, y0=10, x1=50, y1=20)
    )
    finding = Finding(
        id="B01_totals:abc123",
        check_id="B01_totals",
        type="B",
        message="Итоги расходятся.",
        severity="high",
        bucket="findings",
        confidence=1.0,
        compared=[Compared(label="Итог акта", value="1,00", evidence=evidence)] * 2,
        norm=NormRef(source="inconsistency", ref=None, quote=None),
    )
    out_dir = tmp_path / "out" / kit.kit_id
    out_dir.mkdir(parents=True)
    report = Report(
        kit_id=kit.kit_id,
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        model="m",
        findings=[finding],
        skipped=[],
        timings={},
    )
    write_report(report, kit, out_dir, Rules(common=CommonConfig(), checks={}))

    expected = [out_dir / image.src for image in page_images(kit, finding, out_dir)]
    assert finding_images(tmp_path / "out", kit.kit_id, finding.id) == expected
    assert expected


def test_finding_without_images_has_empty_list(tmp_path):
    """У замечания без изображений пустой список."""
    assert finding_images(tmp_path, "kit", "B01_totals:none") == []


def test_without_run_no_report_files(tmp_path):
    """Без прогона файлов отчёта нет."""
    assert result_files(tmp_path, "missing") == []
