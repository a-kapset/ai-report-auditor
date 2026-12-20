"""Общая часть проверок штампов на изображениях G01 и G02.

Штамп читают два канала: OCR и модель. Если они разошлись, извлечение
сохраняет оба прочтения отдельными штампами с `channels_agree = False`.
Нарушение по такому штампу идёт в список «Проверить вручную» с пониженной
уверенностью, а несогласованные штампы того же вида на том же изображении
показываются вторыми прочтениями (`docs/architecture.md`, раздел 6, пояснение
к G01 и G02).
"""

from auditor.config import RuleParams
from auditor.models import Compared, Figure, Finding, Stamp

NORM_KEY = "photo_date_time"
"""Норма регламента о дате и времени съёмки, общая для G01 и G02."""

_DEFAULT_DISAGREEMENT_CONFIDENCE = 0.5
"""Уверенность записи по несогласованному штампу, если в настройках её нет."""

_KIND_LABELS = {"date": "Дата", "time": "Время", "period": "Период"}

_MANUAL_NOTE = " OCR и модель прочитали запись по-разному: сверьте её с изображением."


def stamp_side(figure: Figure, stamp: Stamp) -> Compared:
    """Строит сторону сравнения «штамп на изображении».

    Args:
        figure: Изображение, на котором стоит штамп.
        stamp: Штамп.

    Returns:
        Сторона с записью штампа как есть, его основанием и ID изображения.
    """
    return Compared(
        label=f"{_KIND_LABELS[stamp.kind]} на изображении",
        value=stamp.raw,
        evidence=stamp.evidence,
        entity_id=figure.id,
    )


def stamp_finding(
    check_id: str,
    figure: Figure,
    stamp: Stamp,
    message: str,
    params: RuleParams,
    extra: list[Compared] | None = None,
) -> Finding:
    """Собирает замечание по штампу с учётом согласия каналов.

    Первая сторона сравнения всегда сам штамп, за ней `extra`. Для
    несогласованного штампа добавляются вторые прочтения того же вида с того
    же изображения, список ставится «вручную», а уверенность берётся из
    параметра `disagreement_confidence`. Основание одной модели без строк OCR
    (рамка всего изображения) тоже отправляет запись «вручную»: так требует
    контракт `Evidence`.

    Args:
        check_id: Идентификатор проверки.
        figure: Изображение со штампом.
        stamp: Штамп, нарушивший правило.
        message: Текст замечания для согласованного штампа.
        params: Параметры проверки.
        extra: Дополнительные стороны после штампа, например период комплекта.

    Returns:
        Замечание без полей, которые заполняет реестр.
    """
    compared = [stamp_side(figure, stamp), *(extra or [])]
    bucket = None
    confidence = 1.0
    if not stamp.channels_agree:
        compared.extend(_second_readings(figure, stamp))
        message += _MANUAL_NOTE
        bucket = "manual"
        confidence = float(params.get("disagreement_confidence", _DEFAULT_DISAGREEMENT_CONFIDENCE))
    if stamp.evidence.channel == "vlm" and not stamp.evidence.line_ids:
        bucket = "manual"
    return Finding(
        check_id=check_id,
        message=message,
        bucket=bucket,
        confidence=confidence,
        compared=compared,
        norm_key=NORM_KEY,
    )


def _second_readings(figure: Figure, stamp: Stamp) -> list[Compared]:
    """Находит другие несогласованные прочтения того же вида на изображении.

    Args:
        figure: Изображение.
        stamp: Штамп, по которому выдаётся запись.

    Returns:
        Стороны «второе прочтение» в порядке штампов изображения.
    """
    return [
        Compared(
            label="Второе прочтение",
            value=other.raw,
            evidence=other.evidence,
            entity_id=figure.id,
        )
        for other in figure.stamps
        if other is not stamp and other.kind == stamp.kind and not other.channels_agree
    ]
