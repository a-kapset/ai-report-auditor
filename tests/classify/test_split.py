"""Общие свойства `classify.split` на комплекте из нескольких файлов."""

from auditor import classify
from tests.classify.helpers import doc_of

CONTRACT = doc_of(
    [
        ["ДОГОВОР", "на оказание услуг"],
        ["Приложение № 1", "к Договору", "ТЕХНИЧЕСКОЕ ЗАДАНИЕ"],
        ["Приложение № 2", "к Договору", "Калькуляция"],
    ],
    "contract.pdf",
)
ACT = doc_of([["АКТ", "сдачи-приемки оказанных услуг"], ["подписи"]], "act.pdf")
FIN = doc_of(
    [
        ["ФИНАНСОВЫЙ ОТЧЕТ"],
        ["Финансовый отчет о произведенных Исполнителем затратах"],
        ["ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 1"],
        ["ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 2"],
    ],
    "fin.pdf",
)


def test_every_page_of_every_document_is_covered_once():
    docs = [CONTRACT, ACT, FIN]
    segments = classify.split(docs)
    for doc in docs:
        pages = sorted(
            p for s in segments if s.doc_id == doc.doc_id for p in range(s.page_from, s.page_to + 1)
        )
        assert pages == list(range(1, len(doc.pages) + 1))


def test_segments_follow_document_order_and_pages():
    segments = classify.split([FIN, CONTRACT, ACT])
    order = [(s.doc_id, s.page_from) for s in segments]
    assert order == [
        (FIN.doc_id, 1),
        (FIN.doc_id, 2),
        (FIN.doc_id, 3),
        (FIN.doc_id, 4),
        (CONTRACT.doc_id, 1),
        (CONTRACT.doc_id, 2),
        (CONTRACT.doc_id, 3),
        (ACT.doc_id, 1),
    ]


def test_same_input_gives_same_segments():
    assert classify.split([CONTRACT, ACT, FIN]) == classify.split([CONTRACT, ACT, FIN])


def test_empty_input():
    assert classify.split([]) == []
