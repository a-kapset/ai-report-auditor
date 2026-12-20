"""Редакция регламента по тексту приложения к договору."""

from auditor import classify
from tests.classify.helpers import doc_of

BODY = ["ДОГОВОР", "на оказание услуг"]
HEAD = ["Приложение № 3", "к Договору", "Регламент подготовки отчетной документации"]

OLD = [
    "4.7. Содержательный отчет должен в полной мере",
    "иллюстрировать оказанные услуги в соответствии с ТЗ.",
    "5.7. Отчетные документы, представленные на иностранном языке, должны быть переведены.",
    "6.9. Если объект имеет несколько граней, фотографии отражают все стороны.",
]
NEW = [
    "3.1. В состав отчетной документации входит УПД.",
    "4.7. Все отчетные документы должны быть надлежащего качества и читаемы.",
    "5.7. Все первичные документы должны быть читаемы, подписаны сторонами.",
    "6.9. Текст на представленных скриншотах должен быть читабельным.",
]


def edition(*regulation_pages):
    doc = doc_of([BODY, [*HEAD, *regulation_pages[0]], *regulation_pages[1:]])
    return classify.regulation_edition([doc], classify.split([doc]))


def test_old_edition():
    assert edition(OLD[:2], OLD[2:]) == "old"


def test_new_edition():
    assert edition(NEW[:2], NEW[2:]) == "new"


def test_conflicting_signs_give_none():
    assert edition([OLD[0], OLD[1], NEW[1]]) is None


def test_no_signs_give_none():
    assert edition(["1.1. Общие положения"]) is None


def test_no_regulation_segment_gives_none():
    doc = doc_of([BODY])
    assert classify.regulation_edition([doc], classify.split([doc])) is None


def test_phrase_split_across_lines_is_found():
    # Строки PDF переносят фразу: «надлежащего качества» и «и читаемы» на разных строках.
    lines = ["4.7. Все отчетные документы должны быть надлежащего", "качества и читаемы."]
    assert edition(lines) == "new"
