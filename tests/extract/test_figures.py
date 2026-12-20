import hashlib
import json
from datetime import date, time
from pathlib import Path

import pytest

from auditor import llm
from auditor.extract import figures
from auditor.models import BBox, DateRange, ImageRef, Line, Page, ParsedDocument, Segment, Word

NOVEMBER = DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30))


# --- Построение страниц ---


class Builder:
    """Собирает разобранный документ с рамками строк и изображений."""

    def __init__(self):
        self.next_id = 1
        self.pages = []

    def line(self, text, x, y, channel="text", page=1):
        words, cursor = [], x
        for word in text.split():
            words.append(
                Word(text=word, bbox=BBox(x0=cursor, y0=y, x1=cursor + 5 * len(word), y1=y + 9))
            )
            cursor += 5 * (len(word) + 1)
        line = Line(
            id=self.next_id,
            page=page,
            text=text,
            bbox=BBox(x0=x, y0=y, x1=cursor - 5, y1=y + 9),
            channel=channel,
            words=words,
        )
        self.next_id += 1
        return line

    def row(self, items, y, channel="text", page=1):
        """Строка из слов в заданных местах: так слой склеивает надписи соседних фото."""
        words = [
            Word(text=text, bbox=BBox(x0=x, y0=y, x1=x + 5 * len(text), y1=y + 9))
            for text, x in items
        ]
        line = Line(
            id=self.next_id,
            page=page,
            text=" ".join(text for text, _ in items),
            bbox=BBox(x0=words[0].bbox.x0, y0=y, x1=words[-1].bbox.x1, y1=y + 9),
            channel=channel,
            words=words,
        )
        self.next_id += 1
        return line

    def image(self, n, page, box, lines=()):
        return ImageRef(
            id=f"img:doc00001:{n}",
            page=page,
            bbox=BBox(x0=box[0], y0=box[1], x1=box[2], y1=box[3]),
            path=Path(f"img{n}.png"),
            phash=f"{n:016x}",
            lines=list(lines),
        )

    def page(self, number, lines, images, layer=True):
        self.pages.append(
            Page(
                number=number,
                width=595,
                height=842,
                rotation=0,
                render_dpi=150,
                render_path=Path(f"p{number}.png"),
                has_text_layer=layer,
                readable=True,
                lines=list(lines),
                images=list(images),
            )
        )

    def doc(self):
        sha = hashlib.sha256(str(self.pages).encode()).hexdigest()
        return ParsedDocument(doc_id="doc00001", path=Path("so.pdf"), sha256=sha, pages=self.pages)


def report_segment(doc, kind="content_report"):
    return Segment(
        doc_id=doc.doc_id, kind=kind, primary_kind=None, page_from=1, page_to=len(doc.pages)
    )


def answer(*stamps):
    return {"stamps": [{"kind": k, "raw": r, "picture": p} for k, r, p in stamps]}


def run(monkeypatch, doc, answers, **kwargs):
    """Подменяет модель: ответ выбирается по пути изображения в запросе."""
    seen = []

    def recorded(requests):
        seen.extend(requests)
        replies = []
        for request in requests:
            (image,) = request.images
            reply = answers.get(image.name, answer())
            replies.append(request.schema.model_validate_json(json.dumps(reply)))
        return replies

    monkeypatch.setattr(llm, "ask_all", recorded)
    found = figures.extract(doc, report_segment(doc), **kwargs)
    return found, seen


def agreed(figure):
    return [(s.kind, s.value, s.raw) for s in figure.stamps if s.channels_agree]


# --- Разбор записей ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("14.11.2025 14:300", [("date", date(2025, 11, 14)), ("time", None)]),
        ("09.06.2030 08.25", [("date", date(2030, 6, 9)), ("time", time(8, 25))]),
        (
            "Период 01.06.2025 → 30.06.2025",
            [("period", DateRange(start=date(2025, 6, 1), end=date(2025, 6, 30)))],
        ),
        (
            "01.11.2025 00:00–30.11.2025 23:45",
            [("period", DateRange(start=date(2025, 11, 1), end=date(2025, 11, 30)))],
        ),
        (
            "с 01.07 по 31.07.2025",
            [("period", DateRange(start=date(2025, 7, 1), end=date(2025, 7, 31)))],
        ),
        ("согласовано 8 ноября 2025 в 15:09", [("date", date(2025, 11, 8)), ("time", time(15, 9))]),
        ("2 декабря", [("date", date(2025, 12, 2))]),
        ("Ноябрь", [("period", NOVEMBER)]),
        ("План 17.12.2025", [("date", date(2025, 12, 17))]),
    ],
)
def test_record_on_image_parsed_into_stamps(text, expected):
    """Запись на изображении разбирается в штампы."""
    found = [
        (kind, value) for kind, value, _raw, _span in figures.find_stamps(text, period=NOVEMBER)
    ]
    assert found == expected


@pytest.mark.parametrize(
    "text",
    [
        "11.47",
        "п. 3.2.3",
        "п. 3.2.",
        "3.5",
        "пункт 3.10",
        "Пункт ТЗ 3.1",
        "70 000,00 руб.",
        "Доля 0,10 %",
        "12 чел/час",
        "версия 3.2.1",
    ],
)
def test_numbers_without_date_give_no_stamps(text):
    """Числа без даты не дают штампов."""
    assert figures.find_stamps(text, period=NOVEMBER) == []


def test_impossible_time_kept_as_written():
    """Невозможное время сохраняется как написано."""
    ((kind, value, raw, _span),) = figures.find_stamps("14:300", period=NOVEMBER)
    assert (kind, value, raw) == ("time", None, "14:300")


# --- Два канала на растре ---


def test_period_read_by_both_channels(monkeypatch):
    """Период прочитан обоими каналами."""
    b = Builder()
    ocr = b.line("Период 01.07.2025 → 31.07.2025", 120, 160, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [ocr])])
    doc = b.doc()

    (figure,), _ = run(
        monkeypatch,
        doc,
        {"img1.png": answer(("period", "01.07.2025 → 31.07.2025", 1))},
        period=NOVEMBER,
    )

    (stamp,) = figure.stamps
    assert stamp.kind == "period"
    assert stamp.value == DateRange(start=date(2025, 7, 1), end=date(2025, 7, 31))
    assert stamp.channels_agree and stamp.parse_ok
    assert stamp.evidence.channel == "ocr"
    assert stamp.evidence.line_ids == [ocr.id]
    assert stamp.evidence.bbox.x0 > ocr.bbox.x0  # рамка только вокруг записи, без слова «Период»


def test_one_figure_per_image(monkeypatch):
    """По одной фигуре на изображение."""
    b = Builder()
    b.page(1, [], [b.image(1, 1, (50, 100, 250, 300)), b.image(2, 1, (300, 100, 500, 300))])
    b.page(2, [], [b.image(3, 2, (50, 100, 250, 300))])
    doc = b.doc()

    found, _ = run(monkeypatch, doc, {})

    assert [(f.image_id, f.page_from) for f in found] == [
        ("img:doc00001:1", 1),
        ("img:doc00001:2", 1),
        ("img:doc00001:3", 2),
    ]
    assert len({f.id for f in found}) == 3


def test_channel_disagreement_gives_no_agreed_stamp(monkeypatch):
    """Расхождение каналов не даёт согласованного штампа."""
    b = Builder()
    ocr = b.line("14.11.2025 14:300", 120, 360, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [ocr])])
    doc = b.doc()

    (figure,), _ = run(
        monkeypatch,
        doc,
        {"img1.png": answer(("date", "14.11.2025", 1), ("time", "14:30", 1))},
        period=NOVEMBER,
    )

    assert agreed(figure) == [("date", date(2025, 11, 14), "14.11.2025")]
    times = {(s.raw, s.evidence.channel) for s in figure.stamps if s.kind == "time"}
    assert times == {("14:300", "ocr"), ("14:30", "vlm")}


def test_impossible_time_agreed_when_both_read_same(monkeypatch):
    """Невозможное время согласовано при одинаковом чтении."""
    b = Builder()
    ocr = b.line("14.11.2025 14:300", 120, 360, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [ocr])])
    doc = b.doc()

    (figure,), _ = run(
        monkeypatch,
        doc,
        {"img1.png": answer(("date", "14.11.2025", 1), ("time", "14:300", 1))},
        period=NOVEMBER,
    )

    (stamp,) = [s for s in figure.stamps if s.kind == "time"]
    assert (stamp.value, stamp.raw, stamp.parse_ok, stamp.channels_agree) == (
        None,
        "14:300",
        False,
        True,
    )


def test_model_only_stamp_references_image_bbox(monkeypatch):
    """Штамп только модели ссылается на рамку изображения."""
    b = Builder()
    ocr = b.line("Отчёт 15:09", 120, 360, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [ocr])])
    doc = b.doc()

    (figure,), _ = run(
        monkeypatch, doc, {"img1.png": answer(("date", "4 ноября 2025", 1))}, period=NOVEMBER
    )

    (stamp,) = [s for s in figure.stamps if s.kind == "date"]
    assert not stamp.channels_agree
    assert stamp.evidence.channel == "vlm"
    assert stamp.evidence.bbox == BBox(x0=100, y0=100, x1=500, y1=400)


def test_model_not_called_for_image_without_dates_in_ocr(monkeypatch):
    """Модель не вызывается для изображения без дат в OCR."""
    b = Builder()
    plain = b.line("Доля открытий 0,10 %", 120, 160, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [plain])])
    doc = b.doc()

    (figure,), seen = run(monkeypatch, doc, {})

    assert seen == []
    assert figure.stamps == []


def test_images_outside_segment_skipped(monkeypatch):
    """Изображения вне сегмента пропущены."""
    b = Builder()
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400))])
    b.page(2, [], [b.image(2, 2, (100, 100, 500, 400))])
    doc = b.doc()
    monkeypatch.setattr(llm, "ask_all", lambda requests: [])

    found = figures.extract(
        doc,
        Segment(
            doc_id=doc.doc_id, kind="content_report", primary_kind=None, page_from=2, page_to=2
        ),
    )

    assert [f.image_id for f in found] == ["img:doc00001:2"]


def test_non_report_segment_rejected():
    """Сегмент не отчёта отклоняется."""
    b = Builder()
    b.page(1, [], [])
    doc = b.doc()
    with pytest.raises(ValueError):
        figures.extract(doc, report_segment(doc, kind="tz"))


# --- Скан страницы ---


def test_scan_split_into_images_by_model_response(monkeypatch):
    """Скан делится на картинки по ответу модели."""
    b = Builder()
    body = b.line("Договор от 02.03.2025, отчёт за ноябрь", 60, 80, channel="ocr")
    first = b.line("Период 01.06.2025 → 30.06.2025", 80, 300, channel="ocr")
    second = b.line("14.11.2025 14:300", 80, 600, channel="ocr")
    scan = b.image(1, 1, (0, 0, 595, 842))
    b.page(1, [body, first, second], [scan], layer=False)
    doc = b.doc()

    found, seen = run(
        monkeypatch,
        doc,
        {"img1.png": answer(("period", "01.06.2025 → 30.06.2025", 1), ("time", "14:300", 2))},
        period=NOVEMBER,
    )

    assert len(seen) == 1
    assert [f.image_id for f in found] == ["img:doc00001:1", "img:doc00001:1"]
    assert [agreed(f) for f in found] == [
        [
            (
                "period",
                DateRange(start=date(2025, 6, 1), end=date(2025, 6, 30)),
                "01.06.2025 → 30.06.2025",
            )
        ],
        [("time", None, "14:300")],
    ]
    raws = {s.raw for f in found for s in f.stamps}
    assert "02.03.2025" not in raws  # дата из текста отчёта не штамп изображения


def test_scan_without_model_response_gives_one_figure_without_stamps(monkeypatch):
    """Скан без ответа модели даёт одну фигуру без штампов."""
    b = Builder()
    body = b.line("Договор от 02.03.2025", 60, 80, channel="ocr")
    b.page(1, [body], [b.image(1, 1, (0, 0, 595, 842))], layer=False)
    doc = b.doc()

    found, _ = run(monkeypatch, doc, {})

    assert [(f.image_id, f.stamps) for f in found] == [("img:doc00001:1", [])]


# --- Подписи из текстового слоя ---


def test_photo_caption_goes_to_its_photo_not_neighbors(monkeypatch):
    """Надпись на фото достаётся этому фото, а не соседям."""
    b = Builder()
    # Как в настоящих отчётах: даты трёх фото одной строкой слоя, время строкой ниже.
    labels = [
        b.row([("19.06.2030", 60), ("09.06.2030", 240), ("18.06.2030", 420)], 240),
        b.row([("07.12", 70), ("08.25", 250), ("11.47", 430)], 251),
    ]
    caption = b.line("Рисунок 7 – Стенд во время работы", 60, 290)
    photos = [
        b.image(1, 1, (40, 100, 200, 270)),
        b.image(2, 1, (220, 100, 380, 270)),
        b.image(3, 1, (400, 100, 560, 270)),
    ]
    b.page(1, [*labels, caption], photos)
    doc = b.doc()

    found, _ = run(monkeypatch, doc, {})

    dates = [[s.value for s in f.stamps if s.kind == "date"] for f in found]
    assert dates == [[date(2030, 6, 19)], [date(2030, 6, 9)], [date(2030, 6, 18)]]
    middle = found[1]
    assert all(s.channels_agree and s.evidence.channel == "text" for s in middle.stamps)
    assert [s.value for s in middle.stamps if s.kind == "time"] == [time(8, 25)]


def test_shared_figure_caption_gives_no_photo_stamps(monkeypatch):
    """Общая подпись рисунка не даёт штампов фото."""
    b = Builder()
    caption = b.line("Рисунок 3 – Сборка стенда 16.06.2030", 60, 290)
    photos = [b.image(1, 1, (40, 100, 200, 270)), b.image(2, 1, (220, 100, 380, 270))]
    b.page(1, [caption], photos)
    doc = b.doc()

    found, _ = run(monkeypatch, doc, {})

    assert [f.stamps for f in found] == [[], []]
    assert [f.caption.status for f in found] == ["grounded", "grounded"]
    assert found[0].caption.value.startswith("Рисунок 3")


def test_dated_caption_under_photo_goes_to_nearest(monkeypatch):
    """Подпись с датой под фото достаётся ближайшему."""
    b = Builder()
    label = b.line("03.11.2025 15:00", 60, 278)
    far = b.image(1, 1, (40, 400, 200, 560))
    near = b.image(2, 1, (40, 100, 200, 270))
    b.page(1, [label], [far, near])
    doc = b.doc()

    found, _ = run(monkeypatch, doc, {}, period=NOVEMBER)

    by_image = {f.image_id: [s.raw for s in f.stamps] for f in found}
    assert by_image == {"img:doc00001:1": [], "img:doc00001:2": ["03.11.2025", "15:00"]}


def test_date_in_text_far_from_photo_not_attributed(monkeypatch):
    """Дата в тексте далеко от фото не приписывается."""
    b = Builder()
    text = b.line("Работы выполнены 15.11.2025 в полном объёме.", 60, 700)
    b.page(1, [text], [b.image(1, 1, (40, 100, 200, 270))])
    doc = b.doc()

    (figure,), _ = run(monkeypatch, doc, {}, period=NOVEMBER)

    assert figure.stamps == []
    assert figure.caption.status == "absent"


def test_layer_caption_not_duplicated_by_ocr_reading(monkeypatch):
    """Надпись слоя не дублируется прочтением OCR."""
    b = Builder()
    label = b.line("09.06.2030 08.25", 240, 250)
    ocr = b.line("09.06.2030 08.25", 240, 250, channel="ocr")
    b.page(1, [label], [b.image(1, 1, (220, 100, 380, 270), [ocr])])
    doc = b.doc()

    (figure,), seen = run(monkeypatch, doc, {})

    assert seen == []  # OCR не прочитал ничего сверх надписи слоя
    assert sorted((s.kind, s.evidence.channel) for s in figure.stamps) == [
        ("date", "text"),
        ("time", "text"),
    ]


def test_row_of_times_in_ocr_read_as_time():
    """Ряд времён в OCR читается как время."""
    b = Builder()
    ocr = b.line("09.11", 120, 360, channel="ocr")
    reads = list(figures._line_reads("doc00001", ocr, NOVEMBER))
    assert [(r.kind, r.value) for r in reads] == [("time", time(9, 11))]


def test_model_called_when_ocr_read_more_than_layer(monkeypatch):
    """Модель вызывается, если OCR прочитал больше слоя."""
    b = Builder()
    label = b.line("09.06.2030", 240, 250)
    ocr = b.line("Обновлено 15:09", 240, 150, channel="ocr")
    b.page(1, [label], [b.image(1, 1, (220, 100, 380, 270), [ocr])])
    doc = b.doc()

    (figure,), seen = run(monkeypatch, doc, {"img1.png": answer(("time", "15:09", 1))})

    assert len(seen) == 1
    assert ("time", time(15, 9), "15:09") in agreed(figure)


# --- Срок мероприятия из ТЗ ---

TZ_LINES = [
    "1.4. Срок оказания услуг: с даты заключения договора по дату окончания демонтажа.",
    "1.5. Монтаж 15.06.2030 (14:00–18:00), 16–17.06.2030 (09:00–22:00).",
    "Выставка 18–19.06.2030 (09:00–17:00), 20.06.2030 (09:00–16:00).",
    "Демонтаж 20 июня 2029 г. (16:00–22:00).",
]


def tz_doc():
    b = Builder()
    lines = [b.line(text, 50, 60 + 14 * i) for i, text in enumerate(TZ_LINES)]
    b.page(1, lines, [])
    return b.doc(), [line.id for line in lines]


def stage(name, raw, line, quote=None):
    return {"name": name, "period": {"raw": raw, "quote": quote or raw, "line_ids": [line]}}


def window(monkeypatch, doc, stages):
    def recorded(requests):
        (request,) = requests
        return [request.schema.model_validate_json(json.dumps({"stages": stages}))]

    monkeypatch.setattr(llm, "ask_all", recorded)
    return figures.event_window(doc, report_segment(doc, kind="tz"))


def test_event_window_from_first_to_last_stage_ignoring_date_with_foreign_year(monkeypatch):
    """Срок мероприятия от первого этапа до последнего, без даты с чужим годом."""
    doc, ids = tz_doc()
    stages = [
        stage("Монтаж", "15.06.2030", ids[1]),
        stage("Монтаж", "16–17.06.2030", ids[1]),
        stage("Выставка", "18–19.06.2030", ids[2]),
        stage("Выставка", "20.06.2030", ids[2]),
        stage("Демонтаж", "20 июня 2029", ids[3], "Демонтаж 20 июня 2029 г."),
    ]

    found = window(monkeypatch, doc, stages)

    assert found.status == "grounded"
    assert found.value == DateRange(start=date(2030, 6, 15), end=date(2030, 6, 20))
    assert found.evidence.page == 1


def test_without_stages_no_event_window(monkeypatch):
    """Без этапов срока мероприятия нет."""
    doc, _ = tz_doc()
    assert window(monkeypatch, doc, []) is None


def test_stage_with_invented_quote_excluded_from_event_window(monkeypatch):
    """Этап с выдуманной цитатой в срок не входит."""
    doc, ids = tz_doc()
    stages = [stage("Выставка", "01.06.2026", ids[2]), stage("Монтаж", "15.06.2030", ids[1])]

    found = window(monkeypatch, doc, stages)

    assert found.value == DateRange(start=date(2030, 6, 15), end=date(2030, 6, 15))


def test_event_window_needs_spec_segment():
    """Для срока мероприятия нужен сегмент ТЗ."""
    doc, _ = tz_doc()
    with pytest.raises(ValueError):
        figures.event_window(doc, report_segment(doc))


# --- Потерянная стрелка периода ---


def test_two_consecutive_dates_in_ocr_read_as_period():
    """Две даты подряд в OCR читаются как период."""
    found = figures.find_stamps("Заказы 01.07.2025 31.07.2025 Все кампании", bare_range=True)
    assert [(k, v) for k, v, _r, _s in found] == [
        ("period", DateRange(start=date(2025, 7, 1), end=date(2025, 7, 31)))
    ]


def test_two_consecutive_dates_in_layer_stay_captions_of_different_photos():
    """Две даты подряд в слое остаются надписями разных фото."""
    found = figures.find_stamps("19.06.2030 09.06.2030 18.06.2030")
    assert [k for k, _v, _r, _s in found] == ["date", "date", "date"]


def test_period_from_to_with_time():
    """Период «от-до» с временем разбирается."""
    found = figures.find_stamps("от 01.11.2025 12:00 до 30.11.2025 12:00")
    assert [(k, v) for k, v, _r, _s in found] == [("period", NOVEMBER)]


def test_model_period_with_arrow_agrees_with_ocr_without_arrow(monkeypatch):
    """Период модели со стрелкой согласуется с OCR без стрелки."""
    b = Builder()
    ocr = b.line("Заказы 01.06.2025 30.06.2025 Все кампании", 120, 160, channel="ocr")
    b.page(1, [], [b.image(1, 1, (100, 100, 500, 400), [ocr])])
    doc = b.doc()

    (figure,), _ = run(
        monkeypatch, doc, {"img1.png": answer(("period", "01.06.2025 → 30.06.2025", 1))}
    )

    assert agreed(figure) == [
        (
            "period",
            DateRange(start=date(2025, 6, 1), end=date(2025, 6, 30)),
            "01.06.2025 30.06.2025",
        )
    ]


def test_time_with_seconds_parsed():
    """Время с секундами разбирается."""
    ((kind, value, raw, _span),) = figures.find_stamps("Отправлена 26.11.2025 16:21:37")[1:]
    assert (kind, value, raw) == ("time", time(16, 21, 0), "16:21:37")


def test_time_with_impossible_seconds_not_parsed():
    """Время с невозможными секундами не разбирается."""
    ((kind, value, _raw, _span),) = figures.find_stamps("в 16:21:75")
    assert (kind, value) == ("time", None)


def test_stage_across_new_year_gives_window(monkeypatch):
    """Этап через Новый год даёт окно."""
    b = Builder()
    line = b.line("Проведение 28.12.2030 - 03.01.2031.", 50, 60)
    b.page(1, [line], [])
    doc = b.doc()

    found = window(monkeypatch, doc, [stage("Проведение", "28.12.2030 - 03.01.2031", line.id)])

    assert found.value == DateRange(start=date(2030, 12, 28), end=date(2031, 1, 3))


def test_stage_across_new_year_stays_next_to_next_year_stages(monkeypatch):
    """Этап через Новый год остаётся рядом с этапами следующего года."""
    b = Builder()
    first = b.line("Монтаж 28.12.2030 - 03.01.2031.", 50, 60)
    second = b.line("Выставка 05.01.2031.", 50, 74)
    b.page(1, [first, second], [])
    doc = b.doc()

    found = window(
        monkeypatch,
        doc,
        [
            stage("Монтаж", "28.12.2030 - 03.01.2031", first.id),
            stage("Выставка", "05.01.2031", second.id),
        ],
    )

    assert found.value == DateRange(start=date(2030, 12, 28), end=date(2031, 1, 5))


def test_window_independent_of_order_when_year_votes_tie(monkeypatch):
    """При равенстве голосов за год окно не зависит от порядка."""
    b = Builder()
    first = b.line("Монтаж 10.06.2029.", 50, 60)
    second = b.line("Выставка 12.06.2030.", 50, 74)
    b.page(1, [first, second], [])
    doc = b.doc()
    stages = [stage("Монтаж", "10.06.2029", first.id), stage("Выставка", "12.06.2030", second.id)]

    straight = window(monkeypatch, doc, stages)
    reverse = window(monkeypatch, doc, stages[::-1])

    assert (
        straight.value == reverse.value == DateRange(start=date(2029, 6, 10), end=date(2030, 6, 12))
    )
