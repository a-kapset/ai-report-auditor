import re
from datetime import UTC, datetime
from pathlib import Path

from auditor import report as report_stage
from auditor.config import CommonConfig, Rules
from auditor.models import Kit, Report, Sourced
from tests.factories import make_kit

RULES = Rules(common=CommonConfig(), checks={})


def write(tmp_path: Path, kit: Kit) -> str:
    report = Report(
        kit_id=kit.kit_id,
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        model="m",
        findings=[],
        skipped=[],
        timings={},
    )
    report_stage.write(report, kit, tmp_path, RULES)
    return (tmp_path / "extracted.html").read_text(encoding="utf-8")


def rows(html: str, css_class: str) -> list[str]:
    return [
        " ".join(re.sub(r"<[^>]+>", " ", row).split())
        for row in re.findall(rf'<tr class="{css_class}">(.*?)</tr>', html, flags=re.S)
    ]


def with_price(kit: Kit, price: Sourced) -> Kit:
    row = kit.act_rows[0].model_copy(update={"price": price})
    return kit.model_copy(update={"act_rows": [row]})


def test_each_document_has_own_section(tmp_path):
    """У каждого документа свой раздел."""
    kit = make_kit()

    html = write(tmp_path, kit)

    for doc in kit.documents:
        assert f'data-doc="{doc.doc_id}"' in html
        assert doc.path.name in html


def test_confirmed_value_shown_with_quote(tmp_path):
    """Подтверждённое значение показано с цитатой."""
    kit = make_kit()
    amount = kit.act_rows[0].fact_amount
    assert amount.evidence is not None

    grounded = rows(write(tmp_path, kit), "grounded")

    assert any("fact_amount" in row and amount.evidence.quote in row for row in grounded)


def test_value_without_quote_highlighted(tmp_path):
    """Значение без цитаты выделено."""
    kit = with_price(
        make_kit(), Sourced(value=None, raw="1 500 руб.", evidence=None, status="ungrounded")
    )

    ungrounded = rows(write(tmp_path, kit), "ungrounded")

    assert any("price" in row and "1 500 руб." in row and "без цитаты" in row for row in ungrounded)


def test_missing_value_named(tmp_path):
    """Ненайденное значение названо."""
    absent = rows(write(tmp_path, make_kit()), "absent")

    assert absent
    assert all("не найдено" in row for row in absent)


def test_kit_period_and_regulation_edition_shown(tmp_path):
    """Показаны период комплекта и редакция регламента."""
    html = write(tmp_path, make_kit())

    assert "01.10.2026" in html and "31.10.2026" in html
    assert "новая редакция" in html


def test_document_text_is_escaped(tmp_path):
    """Текст документа экранируется."""
    kit = with_price(
        make_kit(), Sourced(value=None, raw="<b>1 500</b>", evidence=None, status="ungrounded")
    )

    html = write(tmp_path, kit)

    assert "<b>1 500</b>" not in html
    assert "&lt;b&gt;1 500&lt;/b&gt;" in html


def test_page_makes_no_network_requests(tmp_path):
    """Страница не обращается к сети."""
    html = write(tmp_path, make_kit())

    assert "http://" not in html and "https://" not in html
    assert "src=" not in html and "<link" not in html
