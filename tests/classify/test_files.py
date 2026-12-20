"""Тип файла по первой странице, по имени файла и моделью как запасной вариант."""

from auditor import classify
from tests.classify.helpers import blank, doc_of, layout

TITLE = ["СОГЛАСОВАНО УТВЕРЖДАЮ", "Заказчик Исполнитель", "_____ / подпись"]


def kinds(doc):
    return [s.kind for s in classify.split([doc])]


def test_single_purpose_files_get_one_segment_over_all_pages():
    act = doc_of(
        [["АКТ", "сдачи-приемки оказанных услуг", "г. Москва"], ["Подписи сторон"]], "a.pdf"
    )
    assert layout(classify.split([act])) == [("act", None, 1, 2)]


def test_act_with_form_header_is_still_an_act():
    # Шапка «Приложение № 4 к Договору» в акте пакета: это ошибка оформления, а не договор.
    act = doc_of([["Приложение № 4", "к Договору № 1", "АКТ", "сдачи-приемки оказанных услуг"]])
    assert kinds(act) == ["act"]


def test_content_and_financial_reports_by_title_below_approval_block():
    content = doc_of([[*TITLE, "СОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ", "по Договору"]])
    assert kinds(content) == ["content_report"]
    fin = doc_of([["УТВЕРЖДАЮ", "Исполнитель", "ФИНАНСОВЫЙ ОТЧЕТ", "по договору"]])
    assert kinds(fin) == ["fin_title"]


def test_invoice_upd_and_contract():
    invoice = doc_of([["Банк получателя", "Получатель", "Счет на оплату № 7 от 1 мая 2026 г."]])
    assert kinds(invoice) == ["invoice"]
    upd = doc_of([["Универсальный передаточный документ Счет-фактура № 3 от 1 мая 2026"]])
    assert kinds(upd) == ["upd"]
    upd_short = doc_of([["Приложение № 1 к постановлению", "УПД Счет-фактура №3 от 01.05.2026"]])
    assert kinds(upd_short) == ["upd"]
    contract = doc_of([["ДОГОВОР", "на оказание услуг", "г. Москва"]])
    assert kinds(contract) == ["contract_body"]
    numbered = doc_of([["ДОГОВОР № 12-К", "на оказание услуг"]])
    assert kinds(numbered) == ["contract_body"]


def test_report_mentioning_contract_is_not_a_contract():
    # Первая строка «Договор от … № …» над названием отчёта не делает файл договором.
    doc = doc_of([["Договор от 1 марта 2026 года № 7", "СОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ"]])
    assert kinds(doc) == ["content_report"]


def test_file_name_decides_when_first_page_has_no_text():
    scan = blank(doc_of([["x"], ["y"]], "Содержательный отчет за май.pdf"), 1, 2)
    assert layout(classify.split([scan])) == [("content_report", None, 1, 2)]


def test_upd_file_name_wins_over_invoice_word():
    scan = blank(doc_of([["x"]], "Счет-фактура и УПД.pdf"), 1)
    assert kinds(scan) == ["upd"]


def test_model_decides_when_rules_and_name_fail(model):
    scan = blank(doc_of([["x"]], "scan_0001.pdf"), 1)
    requests = model("invoice")
    assert kinds(scan) == ["invoice"]
    assert len(requests) == 1
    # Текста нет: модель получает изображение первой страницы.
    assert list(requests[0].images) == [scan.pages[0].render_path]


def test_model_gets_text_when_page_has_text(model):
    doc = doc_of([["Непонятный заголовок", "текст"]], "scan_0002.pdf")
    requests = model("act")
    assert kinds(doc) == ["act"]
    assert "Непонятный заголовок" in requests[0].user
    assert list(requests[0].images) == []


def test_unknown_file_gets_no_segments(model):
    doc = doc_of([["МЕТОДИЧЕСКИЕ РЕКОМЕНДАЦИИ"]], "notes.pdf")
    model("unknown")
    assert classify.split([doc]) == []


def test_model_is_asked_once_for_all_unresolved_files(model):
    a = blank(doc_of([["x"]], "scan_a.pdf"), 1)
    b = blank(doc_of([["y"]], "scan_b.pdf"), 1)
    requests = model("act", "invoice")
    segments = classify.split([a, b])
    assert [(s.doc_id, s.kind) for s in segments] == [(a.doc_id, "act"), (b.doc_id, "invoice")]
    assert len(requests) == 2


def test_model_not_called_when_rules_decide():
    # Фикстура `model` без ответов падает при любом вызове модели.
    docs = [
        doc_of([["АКТ", "сдачи-приемки"]], "1.pdf"),
        doc_of([["Счет на оплату № 1 от 2 мая 2026 г."]], "2.pdf"),
    ]
    assert [s.kind for s in classify.split(docs)] == ["act", "invoice"]
