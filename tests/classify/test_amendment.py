"""Дополнительное соглашение: в сегменты идёт только его калькуляция (задача 4.8)."""

import pytest

from auditor import classify
from auditor.classify import amendment as amendment_module
from auditor.models import ParsedDocument
from tests.classify.helpers import blank, doc_of, layout

CONTRACT = doc_of(
    [
        ["ДОГОВОР", "на оказание услуг"],
        ["Приложение № 1", "к Договору", "ТЕХНИЧЕСКОЕ ЗАДАНИЕ"],
        ["Приложение № 2", "к Договору", "Калькуляция"],
        ["Приложение № 3", "к Договору", "Регламент подготовки отчетной документации"],
    ],
    "contract.pdf",
)
CONTRACT_LAYOUT = [
    ("contract_body", None, 1, 1),
    ("tz", None, 2, 2),
    ("calculation", None, 3, 3),
    ("regulation", None, 4, 4),
]


def amendment(number: int, *, calculation: bool = True, name: str = "") -> ParsedDocument:
    """Сгенерированное допсоглашение: две страницы текста и, по желанию, калькуляция."""
    pages = [
        [f"Дополнительное соглашение № {number}", "к договору на оказание услуг", "г. Москва"],
        ["1.1. Изложить Приложение № 2 к Договору в редакции Приложения к Соглашению"],
    ]
    if calculation:
        pages += [
            [
                "Приложение",
                f"к Дополнительному соглашению № {number}",
                "Приложение № 2",
                "к Договору",
                "Калькуляция",
            ],
            ["2.1 Рассылка писем шт. 10"],
        ]
    return doc_of(pages, name or f"amendment_{number}.pdf")


def of(segments, doc):
    return layout([s for s in segments if s.doc_id == doc.doc_id])


def test_amendment_gives_only_calculation_segment():
    extra = amendment(1)
    segments = classify.split([extra])
    assert layout(segments) == [("calculation", None, 3, 4)]


def test_contract_calculation_dropped_when_amendment_has_one():
    extra = amendment(1)
    segments = classify.split([CONTRACT, extra])
    assert of(segments, CONTRACT) == [
        ("contract_body", None, 1, 1),
        ("tz", None, 2, 2),
        ("regulation", None, 4, 4),
    ]
    assert of(segments, extra) == [("calculation", None, 3, 4)]


def test_contract_segments_unchanged_without_amendment():
    assert layout(classify.split([CONTRACT])) == CONTRACT_LAYOUT


def test_calculation_of_amendment_with_larger_number_wins():
    first, second = amendment(1), amendment(2)
    # Порядок файлов не важен: побеждает номер соглашения.
    segments = classify.split([second, CONTRACT, first])
    assert [s.doc_id for s in segments if s.kind == "calculation"] == [second.doc_id]
    assert of(segments, first) == []


def test_amendment_number_compared_as_number_not_text():
    tenth, second = amendment(10), amendment(2)
    segments = classify.split([tenth, second])
    assert [s.doc_id for s in segments if s.kind == "calculation"] == [tenth.doc_id]


def test_amendment_without_calculation_keeps_contract_calculation():
    extra = amendment(1, calculation=False)
    segments = classify.split([CONTRACT, extra])
    assert of(segments, CONTRACT) == CONTRACT_LAYOUT
    assert of(segments, extra) == []


def test_later_amendment_without_calculation_keeps_earlier_calculation():
    first, second = amendment(1), amendment(2, calculation=False)
    segments = classify.split([CONTRACT, first, second])
    assert [s.doc_id for s in segments if s.kind == "calculation"] == [first.doc_id]


def test_amendment_recognised_by_file_name_when_page_has_no_text():
    scan = blank(amendment(1, calculation=False, name="Dopolnitelnoe_soglashenie__1.pdf"), 1)
    assert classify.split([CONTRACT, scan]) == classify.split([CONTRACT])


def test_short_russian_file_name_is_amendment():
    scan = blank(amendment(1, calculation=False, name="Допсоглашение 1.pdf"), 1)
    assert classify.split([scan]) == []


def test_amendment_number_taken_from_file_name_when_title_unreadable():
    # Первые страницы сканы без текста: номер берётся из имени файла.
    first = blank(amendment(1, name="Допсоглашение 1.pdf"), 1)
    second = blank(amendment(2, name="Допсоглашение 2.pdf"), 1)
    segments = classify.split([second, first])
    assert [s.doc_id for s in segments if s.kind == "calculation"] == [second.doc_id]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Dopolnitelnoe_soglashenie__1.pdf", 1),
        ("Dopolnitelnoe_soglashenie_12.pdf", 12),
        ("Допсоглашение_10.pdf", 10),
        ("Допсоглашение 2.pdf", 2),
        ("Допсоглашение от 01.02.2026 № 3.pdf", 3),
        ("Дополнительное соглашение No 4 к договору.pdf", 4),
        ("Доп. соглашение 5 от 01.02.2026.pdf", 5),
        ("Допсоглашение от 01.02.2026.pdf", None),
        ("Допсоглашение.pdf", None),
        ("ДС 2.pdf", 2),
        ("ДС№7.pdf", 7),
    ],
)
def test_number_read_from_file_name(name, expected):
    scan = blank(amendment(1, calculation=False, name=name), 1)
    assert amendment_module.number(scan) == expected


@pytest.mark.parametrize(
    "name",
    ["ДС 2.pdf", "ДС№2.pdf", "доп_соглашение 2.pdf", "Доп. соглашение.pdf", "допсоглашение.pdf"],
)
def test_other_amendment_file_names_recognised_without_model(name):
    scan = blank(amendment(1, calculation=False, name=name), 1)
    assert classify.split([scan]) == []


def test_contract_file_name_mentioning_amendment_is_contract():
    # «Договор с допсоглашением» без текста на первой странице: файл договора.
    scan = blank(doc_of([["x"]], "Договор с допсоглашением.pdf"), 1)
    assert [s.kind for s in classify.split([scan])] == ["contract_body"]


def test_model_may_answer_amendment(model):
    scan = blank(doc_of([["x"]], "scan_0002.pdf"), 1)
    model("amendment")
    assert classify.split([scan]) == []
