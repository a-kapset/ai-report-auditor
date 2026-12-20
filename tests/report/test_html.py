import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from auditor import llm, pipeline
from auditor import report as report_stage
from auditor.config import CommonConfig, Rules
from auditor.models import Compared, Finding, Kit, NormRef, Report, SkippedCheck
from tests.factories import make_kit

FIXTURES = Path(__file__).parents[1] / "fixtures"
RULES = Rules(common=CommonConfig(), checks={})


class Outline(HTMLParser):
    """Собирает из report.html замечания по спискам и текст блока пропусков."""

    def __init__(self) -> None:
        super().__init__()
        self.section: str | None = None
        self.group: str | None = None
        self.in_skipped = False
        self.article: dict[str, Any] | None = None
        self.findings: list[dict[str, Any]] = []
        self.empty: list[str] = []
        self.skipped = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "section":
            self.section = values.get("data-bucket")
            self.in_skipped = values.get("id") == "skipped"
        if tag == "div" and "data-doc" in values:
            self.group = values["data-doc"]
        if tag == "article" and "finding" in (values.get("class") or ""):
            self.article = {**values, "bucket": self.section, "group": self.group, "text": ""}
        if tag == "p" and values.get("class") == "empty" and self.section:
            self.empty.append(self.section)

    def handle_endtag(self, tag: str) -> None:
        if tag == "article" and self.article is not None:
            self.findings.append(self.article)
            self.article = None
        if tag == "section":
            self.section = None
            self.group = None
            self.in_skipped = False

    def handle_data(self, data: str) -> None:
        if self.article is not None:
            self.article["text"] += data
        if self.in_skipped:
            self.skipped += data


def outline(html: str) -> Outline:
    parsed = Outline()
    parsed.feed(html)
    return parsed


def text(item: dict[str, Any]) -> str:
    return " ".join(item["text"].split())


@pytest.fixture
def kit() -> Kit:
    return make_kit()


def header(kit: Kit, kind: str):
    return next(h for h in kit.headers if h.kind == kind)


def finding(kit: Kit, finding_id: str = "f1", **fields: Any) -> Finding:
    values: dict[str, Any] = {
        "id": finding_id,
        "check_id": "B01_totals",
        "type": "B",
        "message": "Итог акта 3 000,00 не совпадает с суммой счёта 3 500,00.",
        "recommendation": "Сверьте итог акта с суммой счёта.",
        "severity": "high",
        "bucket": "findings",
        "confidence": 0.9,
        "compared": [
            Compared(
                label="Итог акта", value="3 000,00", evidence=header(kit, "act").total.evidence
            ),
            Compared(
                label="Сумма счёта",
                value="3 500,00",
                evidence=header(kit, "invoice").total.evidence,
            ),
        ],
        "norm": NormRef(source="inconsistency", ref=None, quote=None),
    }
    return Finding(**(values | fields))


def render(tmp_path: Path, kit: Kit, findings=(), silent=(), skipped=(), rules=RULES) -> str:
    report = Report(
        kit_id=kit.kit_id,
        created_at=datetime(2026, 12, 13, 9, 0, tzinfo=UTC),
        model="qwen/test",
        findings=list(findings),
        silent=list(silent),
        skipped=list(skipped),
        timings={},
    )
    report_stage.write(report, kit, tmp_path, rules)
    return (tmp_path / "report.html").read_text(encoding="utf-8")


# --- Два списка ---


def test_findings_and_manual_entries_in_separate_lists(tmp_path, kit):
    """Замечания и записи вручную выводятся в своих списках."""
    html = render(tmp_path, kit, [finding(kit, "f1"), finding(kit, "m1", bucket="manual")])

    assert [(item["bucket"], item["data-id"]) for item in outline(html).findings] == [
        ("findings", "f1"),
        ("manual", "m1"),
    ]


def test_silent_entries_not_in_report(tmp_path, kit):
    """Записи silent в отчёт не попадают."""
    html = render(tmp_path, kit, [finding(kit, "f1")], silent=[finding(kit, "s1")])

    assert [item["data-id"] for item in outline(html).findings] == ["f1"]


def test_empty_lists_say_no_entries(tmp_path, kit):
    """Пустые списки говорят, что записей нет."""
    assert outline(render(tmp_path, kit)).empty == ["findings", "manual"]


# --- Что с чем сравнивалось и где это посмотреть ---


def test_finding_shows_values_quotes_files_and_pages(tmp_path, kit):
    """У замечания видны значения, цитаты, файлы и страницы."""
    act, invoice = header(kit, "act"), header(kit, "invoice")
    files = {doc.doc_id: doc.path.name for doc in kit.documents}

    [item] = outline(render(tmp_path, kit, [finding(kit)])).findings

    content = text(item)
    assert "Итог акта" in content and "3 000,00" in content
    assert "Сумма счёта" in content and "3 500,00" in content
    for evidence in (act.total.evidence, invoice.total.evidence):
        assert evidence is not None
        assert evidence.quote in content
        assert f"{files[evidence.doc_id]}, с. {evidence.page}" in content


def test_side_without_value_named_not_found(tmp_path, kit):
    """Сторона без значения названа «не найдено»."""
    missing = Compared(label="Первичка, с. 2–3", value=None, evidence=None)
    sides = [finding(kit).compared[0], missing]

    [item] = outline(render(tmp_path, kit, [finding(kit, compared=sides)])).findings

    assert "не найдено" in text(item)


def test_severity_confidence_type_and_recommendation_shown(tmp_path, kit):
    """Показаны критичность, уверенность, тип и рекомендация."""
    [item] = outline(render(tmp_path, kit, [finding(kit)])).findings

    content = text(item)
    assert item["data-severity"] == "high" and "высокая" in content
    assert "90 %" in content
    assert item["data-type"] == "B" and "B01_totals" in content
    assert "Сверьте итог акта с суммой счёта." in content


def test_norm_shown_with_clause_and_edition(tmp_path, kit):
    """Норма показана с пунктом и редакцией."""
    norm = NormRef(
        source="regulation", ref="п. 5.9", quote="Документы прикладываются", edition="new"
    )

    [item] = outline(render(tmp_path, kit, [finding(kit, norm=norm)])).findings

    content = text(item)
    assert "п. 5.9" in content
    assert "новая редакция" in content
    assert "Документы прикладываются" in content


def test_conflict_named_as_evidence(tmp_path, kit):
    """Противоречие сведений названо основанием."""
    [item] = outline(render(tmp_path, kit, [finding(kit)])).findings

    assert "противоречие сведений" in text(item)
    assert "не могут противоречить друг другу и условиям договора" in text(item)


def test_skipped_checks_listed_with_reason(tmp_path, kit):
    """Пропущенные проверки перечислены с причиной."""
    skipped = [SkippedCheck(check_id="B01_totals", reason="нет счёта")]

    parsed = outline(render(tmp_path, kit, skipped=skipped))

    assert "B01_totals" in parsed.skipped and "нет счёта" in parsed.skipped


# --- Страница без сети и без подстановки кода ---


def test_document_text_is_escaped(tmp_path, kit):
    """Текст документа экранируется."""
    html = render(tmp_path, kit, [finding(kit, message="<script>alert(1)</script>")])

    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_page_makes_no_network_requests(tmp_path, kit):
    """Страница не обращается к сети."""
    html = render(tmp_path, kit, [finding(kit)])

    assert "http://" not in html and "https://" not in html
    assert "<link" not in html
    # Изображения страниц лежат рядом с отчётом, скрипт фильтров встроен.
    assert all(src.startswith("pages/") for src in re.findall(r'src="([^"]*)"', html))


# --- Группировка и фильтры ---


def sides(kit: Kit, first: str, second: str, page: int = 1) -> list[Compared]:
    by_kind = {"act": "Итог акта", "invoice": "Сумма счёта"}
    result = []
    for kind in (first, second):
        evidence = header(kit, kind).total.evidence
        assert evidence is not None
        evidence = evidence.model_copy(update={"page": page}) if kind == first else evidence
        result.append(Compared(label=by_kind[kind], value="1,00", evidence=evidence))
    return result


def test_findings_grouped_by_document_of_error_place(tmp_path, kit):
    """Замечания сгруппированы по документу места ошибки."""
    files = {doc.doc_id: doc.path.name for doc in kit.documents}
    act_file = files[header(kit, "act").doc_id]
    invoice_file = files[header(kit, "invoice").doc_id]
    found = [
        finding(kit, "invoice-1", compared=sides(kit, "invoice", "act")),
        finding(kit, "act-2", compared=sides(kit, "act", "invoice", page=2)),
        finding(kit, "act-1", compared=sides(kit, "act", "invoice", page=1)),
    ]

    items = outline(render(tmp_path, kit, found)).findings

    # Порядок групп из common.group_order: акт раньше счёта; внутри группы по страницам.
    assert [(item["group"], item["data-id"]) for item in items] == [
        (act_file, "act-1"),
        (act_file, "act-2"),
        (invoice_file, "invoice-1"),
    ]


def test_group_order_comes_from_settings(tmp_path, kit):
    """Порядок групп берётся из настроек."""
    rules = Rules(common=CommonConfig(group_order=["invoice", "act"]), checks={})
    found = [
        finding(kit, "act-1", compared=sides(kit, "act", "invoice")),
        finding(kit, "invoice-1", compared=sides(kit, "invoice", "act")),
    ]

    items = outline(render(tmp_path, kit, found, rules=rules)).findings

    assert [item["data-id"] for item in items] == ["invoice-1", "act-1"]


def test_filters_by_severity_and_type_exist(tmp_path, kit):
    """Есть фильтры по критичности и типу."""
    found = [finding(kit, "f1", type="B"), finding(kit, "f2", type="C", severity="low")]

    html = render(tmp_path, kit, found)

    severities = re.findall(r'data-filter="severity" value="([a-z]+)"', html)
    types = re.findall(r'data-filter="type" value="([A-J])"', html)
    assert severities == ["high", "medium", "low"]
    assert types == ["B", "C"]
    assert "<script>" in html


def test_report_links_to_extracted_page(tmp_path, kit):
    """Отчёт ссылается на страницу извлечённого."""
    html = render(tmp_path, kit, [finding(kit)])

    assert 'href="extracted.html"' in html
    assert (tmp_path / "extracted.html").is_file()


# --- Через команду audit ---


def test_audit_on_kit_err_gives_report_with_one_finding(tmp_path, monkeypatch):
    # Каталога кеша нет: отчёт по чужому kit.json собирается до конца.
    """audit по kit_err даёт отчёт с одним замечанием."""
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "нет кеша"))
    llm.set_client(None)
    out_dir = tmp_path / "out"

    result = pipeline.run(
        None,
        out_dir,
        kit_json=FIXTURES / "kit_err.json",
        rules_path=FIXTURES / "rules_on.yaml",
    )
    llm.set_client(None)

    html = (out_dir / result.kit_id / "report.html").read_text(encoding="utf-8")
    assert [item["bucket"] for item in outline(html).findings] == ["findings"]


def test_act_form_from_contract_belongs_to_contract():
    """Форма акта из договора относится к договору."""
    from auditor.models import Segment
    from auditor.report.kinds import document_kinds

    kit = make_kit()
    form = Segment(doc_id="ffff0000", kind="act_form", primary_kind=None, page_from=5, page_to=5)

    assert document_kinds(kit.model_copy(update={"segments": [form]}))["ffff0000"] == "contract"
