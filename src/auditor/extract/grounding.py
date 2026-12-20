"""Подготовка строк для модели и поиск координат цитаты на разобранной странице."""

import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from decimal import Decimal
from functools import lru_cache

from rapidfuzz.fuzz import partial_ratio, ratio

from auditor import normalize
from auditor.config import CommonConfig, load_rules
from auditor.models import BBox, DateRange, Evidence, Line, Page, ParsedDocument, Sourced, Word

# Знак и внутренние разделители значимы даже при нечётком сравнении текста вокруг числа.
_NUMBERS = re.compile(r"[+−-]?\d+(?:[.,:/–-]\d+)*%?")


def numbered_lines(lines: Iterable[Line]) -> str:
    """Готовит вход для модели с идентификаторами строк исходного документа.

    Args:
        lines: Строки сегмента в порядке чтения.

    Returns:
        Текст с одной строкой на запись и ссылками вида L017.
    """
    return "\n".join(f"L{line.id:03d}: {line.text}" for line in lines)


@lru_cache(maxsize=1)
def _thresholds() -> CommonConfig:
    """Читает правила один раз для всех полей процесса.

    Returns:
        Общие настройки, включая пороги для текста и OCR.
    """
    return load_rules().common


def _word_runs(lines: Iterable[Line], allowed: set[int]) -> Iterator[list[tuple[Line, Word]]]:
    """Разделяет поток слов на непрерывные фрагменты одного канала.

    Args:
        lines: Строки страницы либо одного изображения в порядке чтения.
        allowed: Допустимые номера строк.

    Yields:
        Слова и их исходные строки до разрыва области или смены канала.
    """
    run: list[tuple[Line, Word]] = []
    for line in lines:
        if line.id not in allowed or not line.words or (run and line.channel != run[-1][0].channel):
            if run:
                yield run
            run = []
        if line.id in allowed:
            run.extend((line, word) for word in line.words)
    if run:
        yield run


def _matches(
    words: list[tuple[Line, Word]], target: str, config: CommonConfig, identifier: bool
) -> Iterator[tuple[float, list[tuple[Line, Word]]]]:
    """Сравнивает цитату с фрагментами, сохраняя точное написание чисел.

    Args:
        words: Непустая последовательность пар строки и слова одного канала.
        target: Цитата после приведения регистра и пробелов.
        config: Пороги нечёткого сравнения.
        identifier: Проверять границы буквенной серии номера.

    Yields:
        Оценка сходства и исходные слова каждого подходящего фрагмента.
    """
    threshold = (
        config.grounding_threshold_text
        if words[0][0].channel == "text"
        else config.grounding_threshold_ocr
    )
    numbers = _NUMBERS.findall(target)
    # При поиске короткой цитаты виден контекст за её краями.
    blocked = {
        index
        for index in range(1, len(words))
        if words[index - 1][0].id == words[index][0].id
        and _splits_value(
            words[index - 1][1].text,
            words[index][1].text,
            after_sign=index >= 2
            and words[index - 2][0].id == words[index][0].id
            and words[index - 2][1].text == "№",
            identifier=identifier,
        )
    }
    for start in range(len(words)):
        if start in blocked:
            continue
        fragment = ""
        for end in range(start, len(words)):
            token = " ".join(words[end][1].text.casefold().split())
            fragment = f"{fragment} {token}".strip()
            # Даже при полном совпадении короткой строки более длинная не наберёт порог.
            if 200 * len(target) < threshold * (len(target) + len(fragment)):
                break
            if end + 1 in blocked:
                continue
            score = ratio(target, fragment, score_cutoff=threshold)
            if score and _NUMBERS.findall(fragment) == numbers:
                yield score, words[start : end + 1]


def locate_quote(
    page: Page,
    quote: str,
    line_ids: Sequence[int],
    *,
    doc_id: str,
    scope: Sequence[int] | None = None,
    page_text: bool = False,
    identifier: bool = False,
) -> Evidence | None:
    """Находит однозначное место цитаты и возвращает прочитанные слова с рамкой.

    Args:
        page: Страница, указанная моделью.
        quote: Цитата для поиска.
        line_ids: Названные моделью строки.
        doc_id: Идентификатор документа этой страницы.
        scope: Разрешённые строки сущности или группы, включая промежуточные строки группы.
        identifier: Сохраняет буквенную серию перед цифровой частью номера.
        page_text: Разрешает искать текстовое поле по всей странице при отсутствии области.

    Returns:
        Основание из источника или None при отсутствии или неоднозначности совпадения.
    """
    target = " ".join(quote.casefold().split())
    if not target:
        return None
    streams = [page.lines, *(image.lines for image in page.images)]
    available = {line.id for stream in streams for line in stream}
    allowed = available if scope is None else available.intersection(scope)
    mentioned = available.intersection(line_ids)
    neighbors = {neighbor for num in mentioned for neighbor in range(num - 2, num + 3)}
    tiers = [mentioned & allowed, neighbors & allowed]
    if scope is not None or page_text:
        tiers.append(allowed)

    searched: set[int] = set()
    for tier in tiers:
        if not tier - searched:
            continue
        searched.update(tier)
        best = 0.0
        winner: list[tuple[Line, Word]] = []
        for stream in streams:
            for run in _word_runs(stream, tier):
                for score, match in _matches(run, target, _thresholds(), identifier):
                    if score > best:
                        best, winner = score, match
                    elif score == best:
                        winner = []
        if best and not winner:
            return None
        if not winner:
            for stream in streams:
                for score, match in _wrapped_matches(stream, tier, target, _thresholds()):
                    if score > best:
                        best, winner = score, match
                    elif score == best:
                        winner = []
            if best and not winner:
                return None
        if winner:
            boxes = [word.bbox for _, word in winner]
            return Evidence(
                doc_id=doc_id,
                page=page.number,
                line_ids=list(dict.fromkeys(line.id for line, _ in winner)),
                quote=" ".join(word.text for _, word in winner),
                channel=winner[0][0].channel,
                bbox=BBox(
                    x0=min(b.x0 for b in boxes),
                    x1=max(b.x1 for b in boxes),
                    y0=min(b.y0 for b in boxes),
                    y1=max(b.y1 for b in boxes),
                ),
            )
    return None


WRAP_LINES = 3
"""Сколько строк ниже начала ячейки просматривается в поиске её продолжения."""


def _wrapped_matches(
    lines: Sequence[Line], allowed: set[int], target: str, config: CommonConfig
) -> Iterator[tuple[float, list[tuple[Line, Word]]]]:
    """Ищет цитату, перенесённую внутри ячейки таблицы.

    В текстовом слое строка таблицы идёт одной строкой через все колонки,
    а продолжение ячейки стоит ниже отдельной строкой. Начало цитаты берётся
    из слов одной строки, продолжение из следующих строк того же канала,
    где первое слово колонки стоит под первым словом начала. Правая граница
    колонки проходит по началу следующего слова исходной строки, а если начало
    цитаты закрывает строку, по правому краю её последнего слова. Строка,
    у которой в колонке есть слова, не пропускается: иначе к ячейке
    приклеилась бы соседняя запись. Строки без слов в колонке пропускаются.
    Каждая часть продолжения должна сама найтись в цитате.

    Args:
        lines: Строки страницы либо одного изображения в порядке чтения.
        allowed: Допустимые номера строк.
        target: Цитата после приведения регистра и пробелов.
        config: Пороги нечёткого сравнения.

    Yields:
        Оценка сходства и слова каждого подходящего фрагмента из двух и более строк.
    """
    if " " not in target:
        return
    numbers = _NUMBERS.findall(target)
    for index, line in enumerate(lines):
        if line.id not in allowed or not line.words:
            continue
        threshold = (
            config.grounding_threshold_text
            if line.channel == "text"
            else config.grounding_threshold_ocr
        )
        below = [
            other
            for other in lines[index + 1 : index + 1 + WRAP_LINES]
            if other.channel == line.channel
        ]
        words = line.words
        for start in range(len(words)):
            left = words[start].bbox.x0
            tolerance = max(words[start].bbox.y1 - words[start].bbox.y0, 1.0)
            head = ""
            for end in range(start + 1, len(words) + 1):
                head = f"{head} {' '.join(words[end - 1].text.casefold().split())}".strip()
                if len(head) >= len(target):
                    break
                bound = words[end].bbox.x0 if end < len(words) else words[end - 1].bbox.x1
                taken = [(line, word) for word in words[start:end]]
                fragment = head
                for other in below:
                    column = [
                        word
                        for word in other.words
                        if word.bbox.x0 >= left - tolerance and word.bbox.x1 <= bound + tolerance
                    ]
                    if not column:
                        continue
                    if other.id not in allowed or abs(column[0].bbox.x0 - left) > tolerance:
                        break
                    tail = " ".join(" ".join(word.text.casefold().split()) for word in column)
                    # Каждая часть продолжения сама есть в цитате: нечёткая оценка целого
                    # фрагмента иначе прощает чужую строку той же колонки.
                    if partial_ratio(tail, target) < threshold:
                        break
                    taken = [*taken, *((other, word) for word in column)]
                    fragment = f"{fragment} {tail}"
                    score = ratio(target, fragment, score_cutoff=threshold)
                    if score and _NUMBERS.findall(fragment) == numbers:
                        yield score, taken
                    if len(fragment) >= len(target):
                        break


def _splits_value(
    left: str, right: str, *, after_sign: bool = False, identifier: bool = False
) -> bool:
    """Выявляет пропуск части числа, даты или серии номера на границе слов.

    Args:
        left: Слово слева от границы.
        right: Слово справа от границы.
        identifier: Учитывать серию из одной или двух прописных букв без знака номера.
        after_sign: Перед левым словом отдельно стоит знак номера.

    Returns:
        Истина, если граница разделяет части одного значения.
    """
    if left in {"-", "−", "+"} and right[:1].isdecimal():
        return True
    if identifier and re.fullmatch(r"[А-ЯЁA-Z]{1,2}", left) and right[:1].isdecimal():
        return True
    if (after_sign or left.startswith("№")) and left.lstrip("№").isalpha():
        return right[:1].isdecimal()
    if re.fullmatch(r"[+−-]?\d{1,3}", left) and re.match(r"^\d{3}(?:\D|$)", right):
        return True
    if left.isalpha() and re.fullmatch(r"\d{2}|\d{4}", right):
        month = left
    elif re.fullmatch(r"\d{1,2}", left) and right.isalpha():
        month = right
    else:
        return False
    try:
        normalize.parse_month(month)
    except ValueError:
        return False
    return True


def _contains_raw(quote: str, raw: str, *, identifier: bool = False) -> bool:
    """Проверяет границы исходного значения внутри цитаты.

    Args:
        quote: Прочитанный текст.
        raw: Запись модели до нормализации.
        identifier: Проверять границы буквенной серии номера.

    Returns:
        Истина для целого значения с учётом знака, серии и разрядных пробелов.
        Кавычки-ёлочки на обеих сторонах пропускаются: «30» ноября и 30 ноября
        одна и та же запись.
    """
    quote = " ".join(quote.replace("«", "").replace("»", "").split())
    raw = " ".join(raw.replace("«", "").replace("»", "").split())
    if not raw:
        return False
    for hit in re.finditer(r"(?<!\w)" + re.escape(raw) + r"(?!\w)", quote):
        left, right = quote[: hit.start()], quote[hit.end() :]
        if re.search(r"[+−/-]$|\d[.,:]$", left) or re.match(r"[.,:/-]\w", right):
            continue
        before = left.rstrip().rsplit(" ", 2)
        after_sign = len(before) > 1 and before[-2] == "№"
        if _splits_value(before[-1], raw.split()[0], after_sign=after_sign, identifier=identifier):
            continue
        if _splits_value(raw.split()[-1], right.lstrip().split(" ")[0], identifier=identifier):
            continue
        return True
    return False


def _is_identifier(value: object, raw: str) -> bool:
    """Выбирает строгий поиск для номеров с серией и разрядными пробелами.

    Args:
        value: Значение поля после нормализации.
        raw: Исходная запись либо цитата, если запись отсутствует.

    Returns:
        Истина для строк со знаком номера или похожих на номер с цифрами.
    """
    if not isinstance(value, str):
        return False
    if raw.lstrip().startswith("№"):
        return True
    return any(char.isdecimal() for char in value) and (
        len(value.split()) == 1
        or re.fullmatch(r"(?:[A-ZА-ЯЁ]+\s+)?\d[\d ./–-]*", value.strip()) is not None
    )


def _text_matches(value: str, evidence: Evidence) -> bool:
    """Сверяет текстовое значение с целыми словами цитаты по порогу её канала.

    Args:
        value: Текст, который предложила модель.
        evidence: Основание из найденных слов.

    Returns:
        Истина при достаточном сходстве и точном совпадении числовых частей.
    """
    target = " ".join(value.casefold().split())
    if not target:
        return False
    config = _thresholds()
    threshold = (
        config.grounding_threshold_text
        if evidence.channel == "text"
        else config.grounding_threshold_ocr
    )
    words = evidence.quote.casefold().split()
    numbers = _NUMBERS.findall(target)
    for start in range(len(words)):
        for end in range(start + 1, len(words) + 1):
            fragment = " ".join(words[start:end])
            if 200 * len(target) < threshold * (len(target) + len(fragment)):
                break
            if _NUMBERS.findall(fragment) == numbers and ratio(target, fragment) >= threshold:
                return True
    return False


def _verified_value(
    value: object,
    raw: str,
    found: Evidence,
    identifier: bool,
    period: DateRange | None,
) -> bool:
    """Сверяет значение с написанием в найденной цитате по правилам его типа.

    Args:
        value: Нормализованное значение поля.
        raw: Предполагаемая исходная запись.
        found: Цитата и её координаты.
        identifier: Для номера требуется точное сравнение после нормализации.
        period: Период комплекта для неполных дат.

    Returns:
        Истина при совпадении. Неоднозначные значения отклоняются.
    """
    try:
        if isinstance(value, str) and not identifier:
            if _contains_raw(found.quote, raw) and normalize.normalize_unit(raw) == value:
                return True
            return _text_matches(value, found)
        if not _contains_raw(found.quote, raw, identifier=identifier):
            return False
        if isinstance(value, Decimal):
            # В шапке документа надпись об освобождении от НДС подтверждает нулевой налог.
            if found.quote.casefold().rstrip(".") == "ндс не облагается":
                return value == 0 and raw.casefold().rstrip(".") == "ндс не облагается"
            try:
                amount, _ = normalize.parse_amount(raw)
            except ValueError:
                # Отдельная десятичная цифра и проценты встречаются у ставок и количеств.
                match = re.fullmatch(r"([+-]?\d+(?:[.,]\d{1,2})?)\s*%?", raw.strip())
                if match is None:
                    return False
                amount = Decimal(match[1].replace(",", "."))
            return amount == value
        if isinstance(value, date):
            return normalize.parse_date(raw, period=period) == value
        if isinstance(value, DateRange):
            return normalize.parse_date_range(raw, period=period) == value
        if isinstance(value, str):
            return normalize.normalize_number(raw) == normalize.normalize_number(value)
    except ValueError:
        return False
    return False


def _source_fragments(quote: str) -> Iterator[str]:
    """Выделяет исходную запись, когда модель опустила raw.

    Args:
        quote: Найденный фрагмент документа.

    Yields:
        Цитата целиком, затем её части по границам слов без внешней пунктуации.
    """
    yield quote
    tokens = quote.split()
    for start in range(len(tokens)):
        for end in range(start + 1, len(tokens) + 1):
            fragment = " ".join(tokens[start:end]).strip("«»(),;:")
            if fragment and fragment != quote:
                yield fragment


def verify[T](
    field: Sourced[T],
    doc: ParsedDocument,
    *,
    scope: Sequence[int] | None = None,
    period: DateRange | None = None,
    identifier: bool | None = None,
) -> Sourced[T]:
    """Сверяет значение с цитатой в документе и уточняет рамку основания.

    Если цитата модели не нашлась или не подтвердила значение, ищется сама
    запись raw: у номера из одного слова только в названных моделью строках,
    у текста ещё и в `WRAP_LINES` строках над и под ними. Суммы, даты и номера
    из нескольких слов так не ищутся: в них легко разорвать разряды или
    захватить соседние слова.

    Args:
        field: Поле с предложенной моделью цитатой, значением и номерами строк.
        doc: Разобранный документ с координатами слов.
        scope: Номера допустимых строк сущности либо всей группы.
        period: Период комплекта. Без него дата без года получает статус
            ungrounded: год такой даты берётся только из периода.
        identifier: Признак поля номера, когда тип str допускает и номер, и текст.
            None включает распознавание по записи: знак номера, серия, цифры.

    Returns:
        Поле с найденным основанием либо со статусом ungrounded и исходной записью.
        Поля без исходного основания сохраняют свой статус.
    """
    evidence = field.evidence
    if evidence is None:
        return field
    raw = field.raw or evidence.quote
    is_number = _is_identifier(field.value, raw) if identifier is None else identifier
    page = next((p for p in doc.pages if p.number == evidence.page), None)
    if page is not None and doc.doc_id == evidence.doc_id:
        found = locate_quote(
            page,
            evidence.quote,
            evidence.line_ids,
            doc_id=doc.doc_id,
            scope=scope,
            page_text=isinstance(field.value, str) and not is_number,
            identifier=is_number,
        )
        if found is not None:
            fragments = (raw,) if field.raw else _source_fragments(found.quote)
            for fragment in fragments:
                if _verified_value(field.value, fragment, found, is_number, period):
                    return field.model_copy(update={"evidence": found, "status": "grounded"})
        own = field.raw or ""
        text = isinstance(field.value, str) and not is_number
        single = is_number and isinstance(field.value, str) and len(own.split()) == 1
        if own.strip() and (text or single) and own.strip() != evidence.quote.strip():
            # Цитата модели могла склеить строки не в порядке чтения (ячейка по центру:
            # номер ниже начала наименования). Тогда запись raw ищется в названных строках,
            # а текст ещё и в строках над и под ними, где может лежать часть ячейки.
            named = [*evidence.line_ids]
            if text:
                named += [
                    i + d for i in evidence.line_ids for d in range(-WRAP_LINES, WRAP_LINES + 1)
                ]
            found = locate_quote(
                page,
                own,
                evidence.line_ids,
                doc_id=doc.doc_id,
                scope=named if scope is None else [i for i in named if i in scope],
                identifier=is_number,
            )
            if found is not None and _verified_value(field.value, own, found, is_number, period):
                return field.model_copy(update={"evidence": found, "status": "grounded"})
    return field.model_copy(update={"raw": raw, "evidence": None, "status": "ungrounded"})
