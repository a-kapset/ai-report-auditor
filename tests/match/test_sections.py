"""Сопоставление раздела СО с работой и передача результата в B02."""

from decimal import Decimal

import pytest

from auditor import match
from auditor.models import Claim, Kit, ReportSection, Segment, kit_id_for
from tests.checks.test_rows import B02, run
from tests.factories import found, make_kit, make_parsed_doc, quoted, ungrounded
from tests.match.test_row_matching import position, rows_kit

_NAME = "Подготовка учебных материалов"


def add_section(kit: Kit, number: str, title: str, quantity: str = "3") -> ReportSection:
    """Добавляет синтетический отчёт с номером ТЗ и отдельным заявленным количеством."""
    heading = f"{number} {title}"
    amount = f"Подготовлено {quantity} учебных материалов"
    report = make_parsed_doc([heading, amount], name=f"section-{len(kit.sections)}.pdf")
    section = ReportSection(
        id=f"section:{report.doc_id}:1",
        doc_id=report.doc_id,
        page_from=1,
        page_to=1,
        evidence=found(report, heading),
        tz_number=quoted(report, number, heading),
        title=quoted(report, title, heading),
        claims=[Claim(quantity=quoted(report, Decimal(quantity), amount), subject="материалов")],
        period_mentions=[],
        figure_ids=[],
    )
    kit.sections.append(section)
    kit.documents.append(report)
    kit.kit_id = kit_id_for(doc.doc_id for doc in kit.documents)
    kit.segments.append(
        Segment(
            doc_id=report.doc_id, kind="content_report", page_from=1, page_to=1, primary_kind=None
        )
    )
    return section


def test_section_uses_title_when_local_calculation_number_differs() -> None:
    """Номер пункта ТЗ и порядковый номер работы имеют разные назначения."""
    kit = rows_kit((None, None), ("1", _NAME), ("3.2", "Доставка учебных материалов"))
    section = add_section(kit, "3.2", _NAME)
    expected = kit.work_items[0].id
    for items in (kit.work_items, list(reversed(kit.work_items))):
        [link] = match.link(kit.model_copy(update={"work_items": items}))
        assert (link.kind, link.left_id, link.right_id) == (
            "section_workitem",
            section.id,
            expected,
        )


@pytest.mark.parametrize(
    "case", ["ambiguous", "missing_number", "ungrounded", "foreign", "hard_token"]
)
def test_section_requires_a_unique_supported_position(case: str) -> None:
    """Одинаковые названия, чужая цитата и несовместимые коды не дают пары."""
    names = [("1", _NAME + " M" if case == "hard_token" else _NAME)]
    if case == "ambiguous":
        names.append(("2", _NAME))
    kit = rows_kit((None, None), *names)
    section = add_section(kit, "3.3", _NAME + " S" if case == "hard_token" else _NAME)
    if case == "missing_number":
        section.tz_number = ungrounded("3.3", "3.3")
    elif case == "ungrounded":
        section.title = ungrounded(_NAME, _NAME)
    elif case == "foreign":
        assert section.title.evidence is not None
        section.title.evidence.doc_id = kit.work_items[0].doc_id
    assert match.link(kit) == []


def test_b02_reads_the_link_built_for_the_report_section() -> None:
    """B02 включает подтверждённую цитату СО в замечание о количестве."""
    kit = make_kit()
    kit.sections.clear()
    kit.links.clear()
    name = kit.work_items[0].name.value
    assert name is not None
    section = add_section(kit, "3.2", name)
    kit.links = match.link(kit)
    result = run(kit, B02)
    [finding] = result.findings
    assert finding.compared[0].entity_id == section.id
    assert finding.compared[0].evidence == section.claims[0].quantity.evidence


def test_explicit_tz_reference_disambiguates_similar_neighboring_sections() -> None:
    """Подпункт в основании работы различает соседние одинаковые названия."""
    kit = rows_kit((None, None), ("1", _NAME), ("2", _NAME))
    for i, work in enumerate(kit.work_items, 1):
        reference = f"Выполнение по п. 3.{i} ТЗ"
        doc, fields = position(f"calc-{i}", "work_item", (str(i), _NAME), extra_lines=(reference,))
        kit.documents[i - 1] = doc
        fields["evidence"] = found(doc, reference)
        kit.work_items[i - 1] = work.model_copy(update=fields)
    section = add_section(kit, "3.2", _NAME)
    [link] = match.link(kit)
    assert (link.left_id, link.right_id) == (section.id, kit.work_items[1].id)
