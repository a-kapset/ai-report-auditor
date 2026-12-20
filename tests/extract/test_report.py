import json
from datetime import date
from decimal import Decimal

import pytest

from auditor import llm
from auditor.extract.report import extract
from auditor.models import DateRange, Segment
from tests.factories import make_parsed_doc

OCTOBER = DateRange(start=date(2025, 10, 1), end=date(2025, 10, 31))

LINES = [
    "СОДЕРЖАТЕЛЬНЫЙ ОТЧЁТ",  # L001
    "Отчётный период: с 01.10.2025 по 31.10.2025",  # L002
    "3.1. Рассылка приглашений",  # L003
    "В октябре 2025 года проведено 11 рассылок по базе участников.",  # L004
    "3.2. Проведение семинара",  # L005
    "Семинар проведён 22.10.2025, присутствовали 45 участников.",  # L006
    "В окябре 2025 года подготовлено 3 видеоролика.",  # L007
]


def cell(raw, line, quote=None):
    return {"raw": raw, "line_ids": [line], "quote": quote or raw}


def section(line_ids, number, title, claims=(), periods=()):
    first = line_ids[0]
    return {
        "line_ids": line_ids,
        "tz_number": cell(number, first, f"{number}. {title}") if number else None,
        "title": cell(title, first),
        "claims": list(claims),
        "periods": list(periods),
    }


ANSWER = {
    "sections": [
        section(
            [3, 4],
            "3.1",
            "Рассылка приглашений",
            claims=[{"quantity": cell("11", 4, "проведено 11 рассылок"), "subject": "рассылок"}],
            periods=[cell("октябре 2025", 4, "В октябре 2025 года")],
        ),
        section(
            [5, 6, 7],
            "3.2",
            "Проведение семинара",
            claims=[
                {
                    "quantity": cell("45", 6, "присутствовали 45 участников"),
                    "subject": "участников",
                },
                {"quantity": cell("3", 7, "подготовлено 3 видеоролика"), "subject": "видеоролика"},
            ],
            periods=[cell("окябре 2025", 7, "В окябре 2025 года")],
        ),
    ]
}


@pytest.fixture
def doc():
    return make_parsed_doc(LINES, name="content_report.pdf")


def content_segment(doc, kind="content_report"):
    return Segment(
        doc_id=doc.doc_id, kind=kind, primary_kind=None, page_from=1, page_to=len(doc.pages)
    )


def run(monkeypatch, doc, answer, **kwargs):
    seen = []

    def recorded(requests):
        (request,) = requests
        seen.append(request)
        return [request.schema.model_validate_json(json.dumps(answer))]

    monkeypatch.setattr(llm, "ask_all", recorded)
    sections = extract(doc, content_segment(doc), **kwargs)
    return sections, seen


# --- Разделы и пункты ТЗ ---


def test_section_gets_spec_clause_number_and_title(monkeypatch, doc):
    """Раздел получает номер пункта ТЗ и название."""
    sections, _ = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    assert [(s.tz_number.value, s.tz_number.status) for s in sections] == [
        ("3.1", "grounded"),
        ("3.2", "grounded"),
    ]
    assert [s.title.value for s in sections] == ["Рассылка приглашений", "Проведение семинара"]
    assert [s.id for s in sections] == [f"section:{doc.doc_id}:1", f"section:{doc.doc_id}:2"]


def test_section_evidence_covers_its_lines(monkeypatch, doc):
    """Основание раздела охватывает его строки."""
    sections, _ = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    assert sections[1].evidence is not None
    assert sections[1].evidence.line_ids == [5, 6, 7]
    assert (sections[1].page_from, sections[1].page_to) == (1, 1)


def test_section_without_clause_number_gets_absent(monkeypatch, doc):
    """Раздел без номера пункта получает absent."""
    answer = {"sections": [section([3, 4], None, "Рассылка приглашений")]}

    [found], _ = run(monkeypatch, doc, answer, period=OCTOBER)

    assert found.tz_number.status == "absent"


# --- Заявленные количества ---


def test_declared_quantity_extracted_with_subject(monkeypatch, doc):
    """Заявленное количество извлекается с предметом."""
    sections, _ = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    claims = [(c.quantity.value, c.subject, c.quantity.status) for c in sections[0].claims]
    assert claims == [(Decimal("11"), "рассылок", "grounded")]
    assert sections[0].claims[0].quantity.evidence.line_ids == [4]


def test_quantity_absent_from_line_not_confirmed(monkeypatch, doc):
    """Количество, которого нет в строке, не подтверждается."""
    wrong = section(
        [3, 4],
        "3.1",
        "Рассылка приглашений",
        claims=[{"quantity": cell("12", 4, "проведено 12 рассылок"), "subject": "рассылок"}],
    )

    [found], _ = run(monkeypatch, doc, {"sections": [wrong]}, period=OCTOBER)

    assert found.claims[0].quantity.status == "ungrounded"
    assert found.claims[0].quantity.raw == "12"


def test_quote_from_foreign_section_not_confirmed(monkeypatch, doc):
    # Число 45 стоит в разделе 3.2, а модель отнесла его к разделу 3.1.
    """Цитата из чужого раздела не подтверждается."""
    stray = section(
        [3, 4],
        "3.1",
        "Рассылка приглашений",
        claims=[
            {"quantity": cell("45", 6, "присутствовали 45 участников"), "subject": "участников"}
        ],
    )

    [found], _ = run(monkeypatch, doc, {"sections": [stray]}, period=OCTOBER)

    assert found.claims[0].quantity.status == "ungrounded"


# --- Упоминания периода ---


def test_month_mention_becomes_period(monkeypatch, doc):
    """Упоминание месяца становится периодом."""
    sections, _ = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    [mention] = sections[0].period_mentions
    assert mention.status == "grounded"
    assert mention.value == OCTOBER


def test_typo_in_month_name_does_not_block(monkeypatch, doc):
    # Эталон Д1-10: «В окябре» вместо ноября.
    """Опечатка в названии месяца не мешает."""
    sections, _ = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    [mention] = sections[1].period_mentions
    assert mention.status == "grounded"
    assert mention.value == OCTOBER


def test_year_word_after_period_does_not_block(monkeypatch, doc):
    """Слово года после периода не мешает."""
    with_year_word = section(
        [3, 4], "3.1", "Рассылка приглашений", periods=[cell("октябре 2025 года", 4)]
    )

    [found], _ = run(monkeypatch, doc, {"sections": [with_year_word]}, period=OCTOBER)

    [mention] = found.period_mentions
    assert mention.status == "grounded"
    assert mention.value == OCTOBER


def test_month_without_year_takes_kit_period_year(monkeypatch):
    """Месяц без года берёт год периода комплекта."""
    doc = make_parsed_doc(["1. Раздел", "Работы выполнены в октябре."], name="co.pdf")
    answer = {"sections": [section([1, 2], "1", "Раздел", periods=[cell("октябре", 2)])]}

    [with_period], _ = run(monkeypatch, doc, answer, period=OCTOBER)
    [without_period], _ = run(monkeypatch, doc, answer)

    assert with_period.period_mentions[0].value == OCTOBER
    assert with_period.period_mentions[0].status == "grounded"
    assert without_period.period_mentions[0].status == "ungrounded"


# --- Запрос модели и ошибки ---


def test_model_gets_numbered_segment_lines(monkeypatch, doc):
    """Модель получает пронумерованные строки сегмента."""
    _, seen = run(monkeypatch, doc, ANSWER, period=OCTOBER)

    [request] = seen
    assert "L004: В октябре 2025 года проведено 11 рассылок" in request.user
    assert request.tag.startswith(f"report:{doc.doc_id}")


def test_segment_of_other_kind_rejected(monkeypatch, doc):
    """Сегмент другого вида отклоняется."""
    with pytest.raises(ValueError):
        extract(doc, content_segment(doc, kind="act"))


def test_section_lines_outside_segment_give_error(monkeypatch, doc):
    """Строки раздела вне сегмента дают ошибку."""
    outside = {"sections": [section([3, 99], "3.1", "Рассылка приглашений")]}

    with pytest.raises(ValueError, match="99"):
        run(monkeypatch, doc, outside, period=OCTOBER)


def test_section_on_two_pages(monkeypatch):
    """Раздел на двух страницах извлекается целиком."""
    doc = make_parsed_doc(
        ["1. Рассылка", "Проведено 5 рассылок."],
        extra_pages=[["Продолжение раздела: ещё 2 рассылки."]],
        name="co.pdf",
    )
    answer = {"sections": [section([1, 2, 3], "1", "Рассылка")]}

    [found], _ = run(monkeypatch, doc, answer)

    assert (found.page_from, found.page_to) == (1, 2)


# --- Настоящий PDF: генератор 7.2 и разбор 3.1 ---


def test_generated_content_report_sections_confirmed_on_pdf_parse(monkeypatch, tmp_path):
    """Разделы сгенерированного СО подтверждаются на разборе PDF."""
    from auditor import ingest
    from eval.gen.build import build_kit
    from eval.gen.kits import mini_clean

    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    build_kit(mini_clean(), tmp_path / "kit")
    doc = ingest.parse(tmp_path / "kit" / "content_report.pdf")
    by_text = {line.text: line.id for page in doc.pages for line in page.lines}

    def line_with(fragment):
        return next(line_id for text, line_id in by_text.items() if fragment in text)

    head3, head4 = line_with("3. Проведение онлайн"), line_with("4. Рассылка приглашений")
    hours, mailing = line_with("4 часа"), line_with("Разослано 500")
    answer = {
        "sections": [
            section(
                sorted({head3, hours}),
                "3",
                "Проведение онлайн-трансляции",
                claims=[{"quantity": cell("4", hours, "трансляции 4 часа"), "subject": "часа"}],
            ),
            section(
                sorted({head4, mailing, line_with("в период с 12.10.2026")}),
                "4",
                "Рассылка приглашений участникам",
                claims=[
                    {
                        "quantity": cell("500", mailing, "Разослано 500 приглашений"),
                        "subject": "приглашений",
                    }
                ],
                periods=[cell("с 12.10.2026 по 16.10.2026", line_with("в период с 12.10.2026"))],
            ),
        ]
    }

    third, fourth = run(monkeypatch, doc, answer)[0]

    assert (third.tz_number.status, third.claims[0].quantity.status) == ("grounded", "grounded")
    assert third.claims[0].quantity.value == Decimal("4")
    assert fourth.claims[0].quantity.value == Decimal("500")
    assert fourth.period_mentions[0].status == "grounded"
    assert fourth.period_mentions[0].value == DateRange(
        start=date(2026, 10, 12), end=date(2026, 10, 16)
    )
