import csv
from pathlib import Path

from auditor import pipeline


def read_csv(out_dir: Path, kit_id: str) -> list[dict[str, str]]:
    with (out_dir / kit_id / "findings.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file, delimiter=";"))


def test_csv_row_for_each_finding_of_both_lists(
    stages, kit_min, kit_min_path, make_finding, tmp_path
):
    """CSV содержит строку на каждое замечание обоих списков."""
    doc_id = kit_min.documents[0].doc_id
    stages.result.findings = [
        make_finding(doc_id, 1, finding_id="f1", bucket="findings"),
        make_finding(doc_id, 1, finding_id="m1", bucket="manual"),
    ]

    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    rows = read_csv(tmp_path / "out", kit_min.kit_id)
    assert [(row["id"], row["bucket"]) for row in rows] == [("f1", "findings"), ("m1", "manual")]


def test_silent_entries_not_in_csv(stages, kit_min, kit_min_path, make_finding, tmp_path):
    """Записи silent не попадают в CSV."""
    doc_id = kit_min.documents[0].doc_id
    stages.result.findings = [make_finding(doc_id, 1, finding_id="f1")]
    stages.result.silent = [make_finding(doc_id, 1, finding_id="s1")]

    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    rows = read_csv(tmp_path / "out", kit_min.kit_id)
    assert [row["id"] for row in rows] == ["f1"]


def test_csv_names_evidence_file_and_page(stages, kit_min, kit_min_path, make_finding, tmp_path):
    """CSV называет файл и страницу основания."""
    document = kit_min.documents[0]
    stages.result.findings = [make_finding(document.doc_id, 2, finding_id="f1")]

    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    [row] = read_csv(tmp_path / "out", kit_min.kit_id)
    assert row["file"] == document.path.name
    assert row["page"] == "2"


def test_csv_carries_finding_text_and_both_comparison_sides(
    stages, kit_min, kit_min_path, make_finding, tmp_path
):
    """CSV несёт текст замечания и обе стороны сравнения."""
    doc_id = kit_min.documents[0].doc_id
    stages.result.findings = [
        make_finding(doc_id, 1, finding_id="f1", message="Итог акта больше счёта.")
    ]

    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    [row] = read_csv(tmp_path / "out", kit_min.kit_id)
    assert row["message"] == "Итог акта больше счёта."
    assert "Сумма в акте" in row["compared"]
    assert "Сумма в счёте" in row["compared"]


def test_without_findings_csv_has_only_header(stages, kit_min, kit_min_path, tmp_path):
    """Без замечаний CSV содержит только заголовок."""
    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    text = (tmp_path / "out" / kit_min.kit_id / "findings.csv").read_text(encoding="utf-8-sig")
    assert len(text.splitlines()) == 1
    assert text.startswith("id;")


def test_csv_opens_in_russian_excel_without_import_wizard(stages, kit_min, kit_min_path, tmp_path):
    """CSV открывается русским Excel без мастера импорта."""
    pipeline.run(None, tmp_path / "out", kit_json=kit_min_path)

    raw = (tmp_path / "out" / kit_min.kit_id / "findings.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
