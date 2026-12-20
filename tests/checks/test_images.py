"""Тесты проверок изображений G01, G02 и I01 (задача 8.5).

Комплекты собираются из синтетического содержательного отчёта: одна страница,
изображения с распознанными строками, штампы задаются вручную. Период комплекта
октябрь 2026 года, срок мероприятия, если он нужен, с 10 по 12 октября.
"""

from collections.abc import Sequence
from datetime import date, time
from typing import Literal

from auditor import checks
from auditor.checks import registry
from auditor.config import RuleConfig, Rules
from auditor.models import (
    DateRange,
    Evidence,
    Figure,
    Finding,
    Kit,
    KitMeta,
    ParsedDocument,
    Sourced,
    Stamp,
    kit_id_for,
)
from tests.checks.test_totals import RULES_ON
from tests.factories import absent, make_parsed_doc, quoted, rules_silent

G01 = "G01_image_dates"
G02 = "G02_impossible_stamps"
I01 = "I01_duplicate_images"

PERIOD = DateRange(start=date(2026, 10, 1), end=date(2026, 10, 31))
PERIOD_QUOTE = "с 01.10.2026 по 31.10.2026"
WINDOW = DateRange(start=date(2026, 10, 10), end=date(2026, 10, 12))
WINDOW_QUOTE = "с 10.10.2026 по 12.10.2026"
NOVEMBER = DateRange(start=date(2026, 11, 1), end=date(2026, 11, 30))

HASH = "f0f0f0f0f0f0f0f0"
HASH_NEAR = "f0f0f0f0f0f0f0f3"  # два бита отличаются
HASH_FAR = "0f0f0f0f0f0f0f0f"  # все биты отличаются

type StampValue = date | time | DateRange | None


# --- Сборка комплекта ---


def report(images: Sequence[Sequence[str]], phashes: Sequence[str] = ()) -> ParsedDocument:
    """Содержательный отчёт с изображениями на первой странице.

    Args:
        images: Распознанные строки каждого изображения.
        phashes: pHash изображений по порядку; без него хеши у всех разные.
    """
    doc = make_parsed_doc(
        ["Содержательный отчёт", f"Период {PERIOD_QUOTE}", f"Срок мероприятия {WINDOW_QUOTE}"],
        name="synthetic-images-report.pdf",
        images=images,
    )
    page = doc.pages[0]
    for index, phash in enumerate(phashes):
        page.images[index] = page.images[index].model_copy(update={"phash": phash})
    return doc


def ocr_evidence(doc: ParsedDocument, image_no: int, quote: str) -> Evidence:
    """Основание на строку OCR изображения, в которой стоит цитата."""
    image = doc.pages[0].images[image_no - 1]
    line = next(line for line in image.lines if quote in line.text)
    return Evidence(
        doc_id=doc.doc_id,
        page=1,
        quote=quote,
        bbox=line.bbox,
        channel="ocr",
        line_ids=[line.id],
    )


def vlm_evidence(doc: ParsedDocument, image_no: int, quote: str) -> Evidence:
    """Основание прочтения одной модели: рамка всего изображения."""
    image = doc.pages[0].images[image_no - 1]
    return Evidence(doc_id=doc.doc_id, page=1, quote=quote, bbox=image.bbox, channel="vlm")


def stamp(
    doc: ParsedDocument,
    image_no: int,
    raw: str,
    value: StampValue,
    kind: Literal["date", "time", "period"] = "date",
    *,
    agree: bool = True,
    channel: Literal["ocr", "vlm"] = "ocr",
) -> Stamp:
    """Штамп на изображении; основание OCR берётся по записи `raw`."""
    if channel == "ocr":
        found = ocr_evidence(doc, image_no, raw)
    else:
        found = vlm_evidence(doc, image_no, raw)
    return Stamp(
        kind=kind,
        value=value,
        raw=raw,
        evidence=found,
        parse_ok=value is not None,
        channels_agree=agree,
    )


def figure(doc: ParsedDocument, image_no: int, stamps: Sequence[Stamp], part: int = 0) -> Figure:
    """Изображение отчёта; `part` различает несколько Figure одной вырезки скана."""
    image = doc.pages[0].images[image_no - 1]
    suffix = f"{image_no}.{part}" if part else str(image_no)
    return Figure(
        id=f"fig:{doc.doc_id}:{suffix}",
        doc_id=doc.doc_id,
        page_from=1,
        page_to=1,
        evidence=Evidence(doc_id=doc.doc_id, page=1, quote="", bbox=image.bbox, channel="vlm"),
        image_id=image.id,
        caption=absent(),
        stamps=list(stamps),
    )


def kit(
    doc: ParsedDocument,
    figures: Sequence[Figure],
    *,
    period: bool = True,
    window: Sourced[DateRange] | None = None,
) -> Kit:
    """Комплект из одного отчёта: период октябрь 2026 года, окно задаётся явно."""
    return Kit(
        kit_id=kit_id_for([doc.doc_id]),
        documents=[doc],
        segments=[],
        meta=KitMeta(
            period=quoted(doc, PERIOD, PERIOD_QUOTE) if period else absent(),
            regulation_edition="new",
            event_window=window,
        ),
        headers=[],
        work_items=[],
        act_rows=[],
        fin_rows=[],
        primary_docs=[],
        labor_statements=[],
        sections=[],
        figures=list(figures),
        links=[],
    )


def event_window(doc: ParsedDocument) -> Sourced[DateRange]:
    """Подтверждённый срок мероприятия с 10 по 12 октября."""
    return quoted(doc, WINDOW, WINDOW_QUOTE)


def run_one(check_id: str, data: Kit, rules: Rules = RULES_ON) -> checks.CheckResult:
    """Запускает одну проверку с настоящим реестром норм, остальные выключены."""
    isolated = rules.model_copy(deep=True)
    for other in registry.REGISTRY:
        if other != check_id:
            isolated.checks[other] = RuleConfig(mode="off")
    return checks.run(data, isolated)


def findings(check_id: str, data: Kit, rules: Rules = RULES_ON) -> list[Finding]:
    """Замечания обоих списков одной проверки."""
    return run_one(check_id, data, rules).findings


def with_param(check_id: str, name: str, value: object) -> Rules:
    """Копия тестовых настроек с другим значением параметра проверки."""
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[check_id].params[name] = value
    return rules


# --- G01: даты на изображениях вне периода или срока ---


def test_g01_date_inside_period_gives_nothing() -> None:
    """Дата съёмки внутри периода комплекта замечания не даёт."""
    doc = report([["15.10.2026 10:30"]])
    data = kit(doc, [figure(doc, 1, [stamp(doc, 1, "15.10.2026", date(2026, 10, 15))])])

    assert run_one(G01, data) == checks.CheckResult()


def test_g01_image_without_stamps_gives_nothing() -> None:
    """Изображение без дат замечания не даёт: отсутствие даты не ошибка."""
    doc = report([["Главная страница сайта"]])

    assert findings(G01, kit(doc, [figure(doc, 1, [])])) == []


def test_g01_month_entirely_outside_period_gives_finding() -> None:
    """Месяц на изображении целиком вне периода даёт одно замечание с двумя основаниями."""
    doc = report([["Отчёт за Ноябрь"]])
    shown = stamp(doc, 1, "Ноябрь", NOVEMBER, "period")
    data = kit(doc, [figure(doc, 1, [shown])])

    [found] = findings(G01, data)

    assert found.check_id == G01
    assert found.bucket == "findings"
    assert found.norm is not None and found.norm.ref == "стр.26, п.6.1"
    assert [side.evidence for side in found.compared] == [
        shown.evidence,
        data.meta.period.evidence,
    ]
    assert found.compared[0].value == "Ноябрь"
    assert found.compared[0].entity_id == data.figures[0].id


def test_g01_period_overlapping_kit_period_gives_nothing() -> None:
    """Период на изображении, который заходит в период комплекта, замечания не даёт."""
    doc = report([["01.09.2026 - 05.10.2026"]])
    shown = stamp(
        doc,
        1,
        "01.09.2026 - 05.10.2026",
        DateRange(start=date(2026, 9, 1), end=date(2026, 10, 5)),
        "period",
    )

    assert findings(G01, kit(doc, [figure(doc, 1, [shown])])) == []


def test_g01_period_stamp_is_checked_against_kit_period_not_window() -> None:
    """Штамп-период сверяется с периодом комплекта, даже если есть срок мероприятия."""
    doc = report([["01.10.2026 - 31.10.2026"]])
    shown = stamp(doc, 1, "01.10.2026 - 31.10.2026", PERIOD, "period")
    data = kit(doc, [figure(doc, 1, [shown])], window=event_window(doc))

    assert findings(G01, data) == []


def test_g01_date_outside_period_without_window_gives_finding() -> None:
    """Без срока мероприятия дата сверяется с периодом комплекта."""
    doc = report([["15.11.2026 10:30"]])
    shown = stamp(doc, 1, "15.11.2026", date(2026, 11, 15))
    data = kit(doc, [figure(doc, 1, [shown])])

    [found] = findings(G01, data)

    assert found.compared[0].value == "15.11.2026"
    assert found.compared[1].evidence == data.meta.period.evidence


def test_g01_date_outside_event_window_gives_finding() -> None:
    """Дата внутри периода, но вне срока мероприятия, даёт замечание с основанием срока."""
    doc = report([["20.10.2026 10:30"]])
    data = kit(
        doc,
        [figure(doc, 1, [stamp(doc, 1, "20.10.2026", date(2026, 10, 20))])],
        window=event_window(doc),
    )

    [found] = findings(G01, data)

    assert data.meta.event_window is not None
    assert found.compared[1].evidence == data.meta.event_window.evidence


def test_g01_date_inside_event_window_gives_nothing() -> None:
    """Дата внутри срока мероприятия замечания не даёт."""
    doc = report([["11.10.2026 10:30"]])
    data = kit(
        doc,
        [figure(doc, 1, [stamp(doc, 1, "11.10.2026", date(2026, 10, 11))])],
        window=event_window(doc),
    )

    assert findings(G01, data) == []


def test_g01_ungrounded_window_falls_back_to_period() -> None:
    """Неподтверждённый срок мероприятия не используется: дата сверяется с периодом."""
    doc = report([["20.10.2026 10:30"]])
    window = Sourced(value=WINDOW, raw=WINDOW_QUOTE, evidence=None, status="ungrounded")
    data = kit(
        doc, [figure(doc, 1, [stamp(doc, 1, "20.10.2026", date(2026, 10, 20))])], window=window
    )

    assert findings(G01, data) == []


def test_g01_without_period_and_window_skips_image() -> None:
    """Без периода и срока изображение пропускается, проверка не падает."""
    doc = report([["15.11.2026 10:30", "Ноябрь"]])
    stamps = [
        stamp(doc, 1, "15.11.2026", date(2026, 11, 15)),
        stamp(doc, 1, "Ноябрь", NOVEMBER, "period"),
    ]

    assert run_one(G01, kit(doc, [figure(doc, 1, stamps)], period=False)) == checks.CheckResult()


def test_g01_without_period_date_is_checked_against_window() -> None:
    """Без периода комплекта дата всё равно сверяется со сроком мероприятия."""
    doc = report([["20.10.2026 10:30"]])
    data = kit(
        doc,
        [figure(doc, 1, [stamp(doc, 1, "20.10.2026", date(2026, 10, 20))])],
        period=False,
        window=event_window(doc),
    )

    assert len(findings(G01, data)) == 1


def test_g01_ignores_time_and_unparsed_dates() -> None:
    """Время и дата без значения (год не определён) в G01 не участвуют."""
    doc = report([["15.11 14:300"]])
    stamps = [
        stamp(doc, 1, "15.11", None),
        stamp(doc, 1, "14:300", None, "time"),
    ]

    assert findings(G01, kit(doc, [figure(doc, 1, stamps)])) == []


def test_g01_dates_inside_and_outside_give_finding_by_default() -> None:
    """Даты внутри и вне периода на одном изображении: по умолчанию запись есть."""
    doc = report([["15.10.2026 15.12.2026"]])
    stamps = [
        stamp(doc, 1, "15.10.2026", date(2026, 10, 15)),
        stamp(doc, 1, "15.12.2026", date(2026, 12, 15)),
    ]
    data = kit(doc, [figure(doc, 1, stamps)])

    [found] = findings(G01, data)

    assert found.compared[0].value == "15.12.2026"


def test_g01_suppress_if_inside_silences_mixed_image() -> None:
    """С включённым `suppress_if_inside` дата внутри периода гасит запись по изображению."""
    doc = report([["15.10.2026 15.12.2026"]])
    stamps = [
        stamp(doc, 1, "15.10.2026", date(2026, 10, 15)),
        stamp(doc, 1, "15.12.2026", date(2026, 12, 15)),
    ]
    rules = with_param(G01, "suppress_if_inside", True)

    assert findings(G01, kit(doc, [figure(doc, 1, stamps)]), rules) == []


def test_g01_suppress_if_inside_keeps_image_with_only_outside_dates() -> None:
    """`suppress_if_inside` не гасит изображение, на котором все даты вне периода."""
    doc = report([["15.12.2026 10:30"]])
    rules = with_param(G01, "suppress_if_inside", True)
    data = kit(doc, [figure(doc, 1, [stamp(doc, 1, "15.12.2026", date(2026, 12, 15))])])

    assert len(findings(G01, data, rules)) == 1


def test_g01_suppress_if_inside_is_off_in_default_rules() -> None:
    """В настройках по умолчанию `suppress_if_inside` выключен: так решил заказчик."""
    assert rules_silent().checks[G01].params["suppress_if_inside"] is False


def test_g01_only_photo_with_outside_date_gets_finding() -> None:
    """Из двух фото одного рисунка запись получает только фото с датой вне периода."""
    doc = report([["15.10.2026 10:30"], ["15.12.2026 10:30"]])
    first = figure(doc, 1, [stamp(doc, 1, "15.10.2026", date(2026, 10, 15))])
    second = figure(doc, 2, [stamp(doc, 2, "15.12.2026", date(2026, 12, 15))])

    [found] = findings(G01, kit(doc, [first, second]))

    assert found.compared[0].entity_id == second.id


def test_g01_each_outside_stamp_of_image_gives_own_finding() -> None:
    """Две разные даты вне периода на одном изображении дают две записи."""
    doc = report([["15.11.2026 15.12.2026"]])
    stamps = [
        stamp(doc, 1, "15.11.2026", date(2026, 11, 15)),
        stamp(doc, 1, "15.12.2026", date(2026, 12, 15)),
    ]

    result = findings(G01, kit(doc, [figure(doc, 1, stamps)]))

    assert sorted(item.compared[0].value or "" for item in result) == ["15.11.2026", "15.12.2026"]


def test_g01_disagreeing_channels_give_manual_with_second_reading() -> None:
    """Каналы разошлись, прочтение модели вне периода: запись «вручную» со вторым прочтением."""
    doc = report([["15.10.2026 10:30"]])
    model_read = stamp(doc, 1, "15.11.2026", date(2026, 11, 15), agree=False, channel="vlm")
    ocr_read = stamp(doc, 1, "15.10.2026", date(2026, 10, 15), agree=False)
    data = kit(doc, [figure(doc, 1, [model_read, ocr_read])])

    [found] = findings(G01, data)

    assert found.bucket == "manual"
    assert found.compared[0].evidence == model_read.evidence
    assert ("15.10.2026", ocr_read.evidence) in [
        (side.value, side.evidence) for side in found.compared
    ]
    agreed_doc = report([["15.11.2026 10:30"]])
    agreed_stamp = stamp(agreed_doc, 1, "15.11.2026", date(2026, 11, 15))
    [plain] = findings(G01, kit(agreed_doc, [figure(agreed_doc, 1, [agreed_stamp])]))
    assert found.confidence < plain.confidence


def test_g01_disagreeing_stamp_inside_period_gives_nothing() -> None:
    """Несогласованный штамп, который правило не нарушает, записи не даёт."""
    doc = report([["15.10.2026 10:30"]])
    stamps = [
        stamp(doc, 1, "16.10.2026", date(2026, 10, 16), agree=False, channel="vlm"),
        stamp(doc, 1, "15.10.2026", date(2026, 10, 15), agree=False),
    ]

    assert findings(G01, kit(doc, [figure(doc, 1, stamps)])) == []


def test_g01_skipped_without_figures() -> None:
    """Без изображений проверка пропущена с причиной."""
    doc = report([])

    result = run_one(G01, kit(doc, []))

    assert [(item.check_id, item.reason) for item in result.skipped] == [(G01, "нет изображений")]


# --- G02: невозможные дата и время ---


def test_g02_possible_time_and_date_give_nothing() -> None:
    """Возможные время и дата замечания не дают."""
    doc = report([["15.10.2026 14:30"]])
    stamps = [
        stamp(doc, 1, "15.10.2026", date(2026, 10, 15)),
        stamp(doc, 1, "14:30", time(14, 30), "time"),
    ]

    assert run_one(G02, kit(doc, [figure(doc, 1, stamps)])) == checks.CheckResult()


def test_g02_impossible_time_with_agreeing_channels_gives_plain_finding() -> None:
    """«12:200» при согласии каналов даёт обычную запись с записью как есть."""
    doc = report([["01.10.2026 12:200"]])
    shown = stamp(doc, 1, "12:200", None, "time")
    data = kit(doc, [figure(doc, 1, [shown])])

    [found] = findings(G02, data)

    assert found.bucket == "findings"
    assert found.norm is not None and found.norm.ref == "стр.26, п.6.1"
    assert found.compared[0].value == "12:200"
    assert found.compared[0].evidence == shown.evidence
    assert found.compared[0].entity_id == data.figures[0].id


def test_g02_impossible_date_gives_finding() -> None:
    """Невозможная дата «31.02.2026» даёт запись."""
    doc = report([["31.02.2026 10:30"]])

    [found] = findings(G02, kit(doc, [figure(doc, 1, [stamp(doc, 1, "31.02.2026", None)])]))

    assert found.compared[0].value == "31.02.2026"


def test_g02_date_without_year_is_not_impossible() -> None:
    """Дата без года, которую не удалось дополнить годом, невозможной не считается."""
    doc = report([["15.11 10:30"]])

    assert findings(G02, kit(doc, [figure(doc, 1, [stamp(doc, 1, "15.11", None)])])) == []


def test_g02_time_read_as_date_is_not_impossible() -> None:
    """Модель назвала датой время «09.15»: запись читается как время, G02 молчит."""
    doc = report([["09.05.2026 09.15"]])
    shown = stamp(doc, 1, "09.15", None, agree=False, channel="vlm")

    assert findings(G02, kit(doc, [figure(doc, 1, [shown])])) == []


def test_g02_date_without_year_impossible_as_time_and_date_gives_finding() -> None:
    """«31.13» без года не бывает ни датой, ни временем: запись есть."""
    doc = report([["31.13 10:30"]])

    assert len(findings(G02, kit(doc, [figure(doc, 1, [stamp(doc, 1, "31.13", None)])]))) == 1


def test_g02_disagreeing_channels_give_manual_with_second_reading() -> None:
    """OCR прочитал «12:200», модель «12:20»: запись «вручную» со вторым прочтением."""
    doc = report([["01.10.2026 12:200"]])
    ocr_read = stamp(doc, 1, "12:200", None, "time", agree=False)
    model_read = stamp(doc, 1, "12:20", time(12, 20), "time", agree=False, channel="vlm")
    data = kit(doc, [figure(doc, 1, [ocr_read, model_read])])

    [found] = findings(G02, data)

    assert found.bucket == "manual"
    assert found.compared[0].evidence == ocr_read.evidence
    assert ("12:20", model_read.evidence) in [
        (side.value, side.evidence) for side in found.compared
    ]


def test_g02_skipped_without_figures() -> None:
    """Без изображений проверка пропущена с причиной."""
    result = run_one(G02, kit(report([]), []))

    assert [(item.check_id, item.reason) for item in result.skipped] == [(G02, "нет изображений")]


# --- I01: одинаковые изображения ---

SCREEN_OCTOBER = ["Личный кабинет", "Период 01.10.2026 - 31.10.2026", "Заявок: 12"]
SCREEN_NOVEMBER = ["Личный кабинет", "Период 01.11.2026 - 30.11.2026", "Заявок: 7"]


def two_images(
    first: Sequence[str], second: Sequence[str], phashes: tuple[str, str]
) -> tuple[ParsedDocument, Kit]:
    """Отчёт с двумя изображениями и двумя Figure без штампов."""
    doc = report([first, second], phashes)
    return doc, kit(doc, [figure(doc, 1, []), figure(doc, 2, [])])


def test_i01_different_images_give_nothing() -> None:
    """Разные хеши и разный текст замечания не дают."""
    _, data = two_images(SCREEN_OCTOBER, ["Фото стенда"], (HASH, HASH_FAR))

    assert run_one(I01, data) == checks.CheckResult()


def test_i01_same_hash_and_text_give_finding() -> None:
    """Совпали хеш и текст: одна запись, первым идёт повтор, вторым первое изображение."""
    doc, data = two_images(SCREEN_OCTOBER, SCREEN_OCTOBER, (HASH, HASH))

    [found] = findings(I01, data)

    first, second = doc.pages[0].images
    assert found.check_id == I01
    assert found.norm is not None and found.norm.source == "inconsistency"
    assert [side.entity_id for side in found.compared] == [data.figures[1].id, data.figures[0].id]
    assert [side.evidence.bbox for side in found.compared if side.evidence] == [
        second.bbox,
        first.bbox,
    ]


def test_i01_near_hash_and_same_text_give_finding() -> None:
    """Близкие хеши при одинаковом тексте считаются одинаковым изображением."""
    _, data = two_images(SCREEN_OCTOBER, SCREEN_OCTOBER, (HASH, HASH_NEAR))

    assert len(findings(I01, data)) == 1


def test_i01_near_hash_and_different_text_give_nothing() -> None:
    """Скриншоты одной системы за разные месяцы: хеш близок, текст разный, записи нет."""
    _, data = two_images(SCREEN_OCTOBER, SCREEN_NOVEMBER, (HASH, HASH_NEAR))

    assert findings(I01, data) == []


def test_i01_far_hash_and_same_text_give_nothing() -> None:
    """Одного совпадения текста мало: при далёких хешах записи нет."""
    _, data = two_images(SCREEN_OCTOBER, SCREEN_OCTOBER, (HASH, HASH_FAR))

    assert findings(I01, data) == []


def test_i01_photos_without_text_compared_by_hash() -> None:
    """Два фото без текста с одинаковым хешем дают запись."""
    _, data = two_images([], [], (HASH, HASH))

    assert len(findings(I01, data)) == 1


def test_i01_hash_distance_is_a_parameter() -> None:
    """Порог расстояния хешей берётся из настроек."""
    _, data = two_images(SCREEN_OCTOBER, SCREEN_OCTOBER, (HASH, HASH_NEAR))

    assert findings(I01, data, with_param(I01, "phash_distance", 1)) == []


def test_i01_figures_of_one_scan_image_are_not_duplicates() -> None:
    """Несколько Figure одной вырезки скана сами себе не повтор."""
    doc = report([SCREEN_OCTOBER], [HASH])
    data = kit(doc, [figure(doc, 1, [], part=1), figure(doc, 1, [], part=2)])

    assert findings(I01, data) == []


def test_i01_three_same_images_give_two_findings_against_first() -> None:
    """Три одинаковых изображения: каждый повтор сравнивается с первым."""
    doc = report([SCREEN_OCTOBER] * 3, [HASH] * 3)
    data = kit(doc, [figure(doc, number, []) for number in (1, 2, 3)])

    result = findings(I01, data)

    assert sorted((item.compared[0].entity_id, item.compared[1].entity_id) for item in result) == [
        (data.figures[1].id, data.figures[0].id),
        (data.figures[2].id, data.figures[0].id),
    ]


def test_i01_skipped_without_figures() -> None:
    """Без изображений проверка пропущена с причиной."""
    result = run_one(I01, kit(report([]), []))

    assert [(item.check_id, item.reason) for item in result.skipped] == [(I01, "нет изображений")]
