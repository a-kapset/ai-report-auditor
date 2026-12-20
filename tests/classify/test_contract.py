"""Разрезка договора на текст, ТЗ, калькуляцию, регламент и форму акта."""

from auditor import classify
from tests.classify.helpers import doc_of, layout

BODY = ["ДОГОВОР", "на оказание услуг", "1. Предмет договора"]
BODY_2 = ["2. Цена договора", "по форме согласно Приложению № 4 к настоящему Договору"]


def appendix(number: int, *title: str, to: str = "к Договору") -> list[str]:
    return [f"Приложение № {number}", to, *title, "1. Первый пункт"]


def test_contract_with_four_appendices():
    doc = doc_of(
        [
            BODY,
            BODY_2,
            appendix(1, "ТЕХНИЧЕСКОЕ ЗАДАНИЕ"),
            ["2. Требования"],
            appendix(2, "Калькуляция"),
            appendix(3, "Регламент подготовки отчетной документации"),
            ["5.1. Финансовый отчет"],
            appendix(4, "Форма", "АКТ", "сдачи-приемки оказанных услуг"),
            ["Подписи сторон"],
        ]
    )
    assert layout(classify.split([doc])) == [
        ("contract_body", None, 1, 2),
        ("tz", None, 3, 4),
        ("calculation", None, 5, 5),
        ("regulation", None, 6, 7),
        ("act_form", None, 8, 9),
    ]


def test_appendix_to_tz_continues_tz():
    # «Приложение № 2 к Техническому заданию» не начинает калькуляцию.
    doc = doc_of(
        [
            BODY,
            appendix(1, "ТЕХНИЧЕСКОЕ ЗАДАНИЕ"),
            appendix(1, "Требования к качеству", to="к Техническому заданию"),
            ["Приложение 2", "к Техническому заданию", "Технические характеристики"],
            appendix(2, "Калькуляция"),
        ]
    )
    assert layout(classify.split([doc])) == [
        ("contract_body", None, 1, 1),
        ("tz", None, 2, 4),
        ("calculation", None, 5, 5),
    ]


def test_estimate_and_specification_are_calculation():
    for title in ("Смета", "СПЕЦИФИКАЦИЯ", "Калькуляция (смета)"):
        doc = doc_of([BODY, appendix(1, "Техническое задание"), appendix(2, title)])
        assert [s.kind for s in classify.split([doc])] == ["contract_body", "tz", "calculation"]


def test_contract_without_act_form():
    doc = doc_of(
        [
            BODY,
            appendix(1, "Техническое задание"),
            appendix(2, "Калькуляция"),
            appendix(3, "Регламент подготовки отчетной документации"),
            ["6.1. Фотоматериалы"],
        ]
    )
    assert [s.kind for s in classify.split([doc])] == [
        "contract_body",
        "tz",
        "calculation",
        "regulation",
    ]


def test_reference_to_appendix_inside_text_does_not_cut():
    doc = doc_of([BODY, ["Услуги оказываются по ТЗ", "(Приложение № 1 к Договору)."], BODY_2])
    assert layout(classify.split([doc])) == [("contract_body", None, 1, 3)]


def test_unknown_appendix_continues_previous_part():
    doc = doc_of([BODY, appendix(1, "Техническое задание"), appendix(5, "Перечень сокращений")])
    assert layout(classify.split([doc])) == [("contract_body", None, 1, 1), ("tz", None, 2, 3)]


def test_segments_cover_every_page_once():
    doc = doc_of([BODY, appendix(1, "Техническое задание"), ["..."], appendix(2, "Калькуляция")])
    pages = [p for s in classify.split([doc]) for p in range(s.page_from, s.page_to + 1)]
    assert pages == [1, 2, 3, 4]
