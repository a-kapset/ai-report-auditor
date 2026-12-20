"""Реестр проверок: регистрация декоратором, запуск по настройкам и поля реестра.

Проверка регистрируется декоратором `@check` в своём модуле пакета
`auditor.checks`; общего списка, который правили бы все, нет. Пакет
импортирует свои модули сам, поэтому новая проверка начинает работать,
как только её файл лежит в `checks/`.

`run` запускает проверки по `Rules` и после каждой подставляет поля реестра:
отпечаток `id`, `type` из декоратора, `severity`, `bucket` и `recommendation`
из настроек (значение проверки важнее), норму с редакцией комплекта.
Затем умножает уверенность на коэффициент канала, переносит записи
с низкой уверенностью в список «вручную», отбрасывает неготовые замечания
и склеивает одинаковые отпечатки.
"""

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from auditor.config import CommonConfig, Norms, RuleConfig, RuleParams, Rules, load_norms
from auditor.models import Compared, Finding, Kit, NormRef, SkippedCheck, validate_ready

log = logging.getLogger("auditor.checks")

CheckType = Literal["A", "B", "C", "D", "E", "F", "G", "H", "I", "J"]
CheckFunc = Callable[[Kit, RuleParams], list[Finding]]


def _headers(kind: str) -> Callable[[Kit], bool]:
    """Готовит признак наличия шапки документа заданного вида."""
    return lambda kit: any(header.kind == kind for header in kit.headers)


def _entities(name: str) -> Callable[[Kit], bool]:
    """Готовит признак непустого списка сущностей комплекта."""
    return lambda kit: bool(getattr(kit, name))


NEEDS: dict[str, tuple[str, Callable[[Kit], bool]]] = {
    "act": ("нет акта", _headers("act")),
    "upd": ("нет УПД", _headers("upd")),
    "invoice": ("нет счёта", _headers("invoice")),
    "content_report": ("нет содержательного отчёта", _headers("content_report")),
    "fin_report": ("нет финансового отчёта", _headers("fin_report")),
    "work_items": ("нет калькуляции", _entities("work_items")),
    "act_rows": ("нет строк акта или УПД", _entities("act_rows")),
    "fin_rows": ("нет строк финансовой таблицы", _entities("fin_rows")),
    "primary_docs": ("нет первички", _entities("primary_docs")),
    "labor_statements": ("нет бухгалтерских справок", _entities("labor_statements")),
    "sections": ("нет разделов содержательного отчёта", _entities("sections")),
    "figures": ("нет изображений", _entities("figures")),
    "links": ("нет связей между документами", _entities("links")),
    "period": ("период комплекта не определён", lambda kit: kit.meta.period.status == "grounded"),
    "event_window": (
        "срок мероприятия не определён",
        lambda kit: (
            kit.meta.event_window is not None and kit.meta.event_window.status == "grounded"
        ),
    ),
}
"""Данные, которые проверка может назвать в `needs` и `optional`: причина пропуска и признак."""


@dataclass(frozen=True)
class CheckSpec:
    """Зарегистрированная проверка."""

    id: str
    type: CheckType
    needs: tuple[str, ...]
    optional: tuple[str, ...]
    func: CheckFunc


@dataclass
class CheckResult:
    """Результат `run`: замечания обоих списков, записи режима silent и пропуски."""

    findings: list[Finding] = field(default_factory=list)
    silent: list[Finding] = field(default_factory=list)
    skipped: list[SkippedCheck] = field(default_factory=list)


class UnknownNormError(Exception):
    """Ключа нормы, который вернула проверка, нет в реестре норм действующей редакции."""


REGISTRY: dict[str, CheckSpec] = {}
"""Проверки по идентификатору."""


def check(
    *,
    id: str,
    type: CheckType,
    needs: Sequence[str] = (),
    optional: Sequence[str] = (),
) -> Callable[[CheckFunc], CheckFunc]:
    """Регистрирует проверку.

    Проверка получает комплект и свои параметры из настроек и возвращает
    замечания с заполненными `message`, `compared`, `confidence` и `norm_key`.
    В `confidence` она пишет минимум оценок использованных связей (1.0, если
    связей нет); коэффициент канала умножает реестр. Проверка не вызывает
    модель, не читает файлы и не ходит в сеть.

    Args:
        id: Идентификатор вида `B01_totals`; по нему проверку находят настройки.
        type: Тип замечаний по типологии раздела 1 архитектуры.
        needs: Данные из `NEEDS`, без которых проверка не имеет смысла.
        optional: Данные из `NEEDS`, которые проверка использует, если они есть.

    Returns:
        Декоратор, который возвращает функцию проверки без изменений.

    Raises:
        ValueError: Имя данных не из `NEEDS` или проверка с таким `id` уже есть.
    """
    unknown = [name for name in (*needs, *optional) if name not in NEEDS]
    if unknown:
        raise ValueError(f"Проверка {id}: неизвестные данные {', '.join(unknown)}.")

    def register(func: CheckFunc) -> CheckFunc:
        if id in REGISTRY:
            raise ValueError(f"Проверка {id} уже зарегистрирована.")
        REGISTRY[id] = CheckSpec(id, type, tuple(needs), tuple(optional), func)
        return func

    return register


def run(kit: Kit, rules: Rules, *, norms: Norms | None = None) -> CheckResult:
    """Запускает проверки комплекта по настройкам.

    Проверки идут в порядке идентификаторов. Режим `off` не запускает проверку
    и в пропуски её не пишет. Режим `silent` считает проверку и пишет её записи
    в `silent` и в журнал. Проверка без данных из `needs` попадает в `skipped`
    с причиной.

    Args:
        kit: Комплект со связями.
        rules: Настройки прогона.
        norms: Реестр норм; `None` означает чтение из `rules/` репозитория.

    Returns:
        Замечания, записи silent и пропуски.

    Raises:
        UnknownNormError: Проверка вернула ключ нормы, которого нет в реестре.
    """
    norms = load_norms() if norms is None else norms
    result = CheckResult()
    for check_id in sorted(REGISTRY):
        spec = REGISTRY[check_id]
        config = rules.checks.get(check_id, RuleConfig())
        if config.mode == "off":
            continue
        missing = [name for name in spec.needs if not NEEDS[name][1](kit)]
        if missing:
            reason = "; ".join(NEEDS[name][0] for name in missing)
            result.skipped.append(SkippedCheck(check_id=check_id, reason=reason))
            continue
        target = result.silent if config.mode == "silent" else result.findings
        seen = {item.id for item in target}
        for raw in spec.func(kit, dict(config.params)):
            finding = _complete(raw, spec, config, kit, rules.common, norms)
            problems = validate_ready(finding)
            if problems:
                log.error("%s: замечание отброшено: %s", check_id, "; ".join(problems))
                continue
            if finding.id in seen:
                continue
            seen.add(finding.id)
            target.append(finding)
            if config.mode == "silent":
                log.info("silent %s %s: %s", check_id, finding.id, finding.message)
    return result


def confidence(scores: Iterable[float], channels: Iterable[str], common: CommonConfig) -> float:
    """Общая функция уверенности.

    Args:
        scores: Оценки использованных связей; без связей уверенность 1.0.
        channels: Каналы оснований замечания.
        common: Общие настройки с коэффициентами каналов.

    Returns:
        Минимум оценок, умноженный на коэффициент худшего канала.
        Канал, которого нет в настройках, получает коэффициент 1.0.
    """
    base = min(scores, default=1.0)
    factor = min((common.channel_factor.get(channel, 1.0) for channel in channels), default=1.0)
    return base * factor


def fingerprint(check_id: str, compared: Sequence[Compared]) -> str:
    """Строит отпечаток замечания.

    В отпечаток входят проверка и для каждой стороны сравнения документ,
    страница и строки основания, ID сущности при наличии и нормализованное
    значение. Разные ID сущностей различают находки на одной физической строке.
    При отсутствии ID сущности сохраняется прежний отпечаток. Подпись стороны
    на него не влияет.

    Args:
        check_id: Идентификатор проверки.
        compared: Стороны сравнения.

    Returns:
        Строка вида `B01_totals:3f9a1c2e0b7d`.
    """
    parts: list[object] = [check_id]
    for side in compared:
        evidence = side.evidence
        place: list[object] = (
            [evidence.doc_id, evidence.page, evidence.line_ids] if evidence else [None, None, []]
        )
        if side.entity_id is not None:
            place.append(side.entity_id)
        value = " ".join(side.value.split()).lower() if side.value is not None else None
        parts.append([*place, value])
    digest = hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:12]
    return f"{check_id}:{digest}"


def _complete(
    finding: Finding,
    spec: CheckSpec,
    config: RuleConfig,
    kit: Kit,
    common: CommonConfig,
    norms: Norms,
) -> Finding:
    """Подставляет поля реестра в замечание проверки.

    Args:
        finding: Замечание, как его вернула проверка.
        spec: Зарегистрированная проверка.
        config: Настройки проверки.
        kit: Комплект; из него берётся редакция регламента.
        common: Общие настройки.
        norms: Реестр норм.

    Returns:
        Копия замечания с заполненными полями реестра; модель не перепроверяется.
    """
    norm, undefined_edition = _norm(finding, spec.id, kit, norms)
    channels = [side.evidence.channel for side in finding.compared if side.evidence]
    score = confidence([finding.confidence], channels, common)
    bucket = finding.bucket or config.bucket
    message = finding.message
    if undefined_edition:
        bucket = "manual"
        message = f"{message} (редакция регламента не определена)"
    if score < common.confidence_threshold:
        bucket = "manual"
    return finding.model_copy(
        update={
            "id": fingerprint(spec.id, finding.compared),
            "check_id": spec.id,
            "type": spec.type,
            "severity": finding.severity or config.severity,
            "bucket": bucket,
            "recommendation": finding.recommendation or config.recommendation,
            "confidence": score,
            "message": message,
            "norm": norm,
        }
    )


def _norm(finding: Finding, check_id: str, kit: Kit, norms: Norms) -> tuple[NormRef, bool]:
    """Находит норму замечания в реестре норм редакции комплекта.

    Без ключа нормы и при норме с пометкой `absent` замечание становится
    противоречием сведений. Если редакция регламента не определена, берётся
    новая, а замечание по регламенту уходит в список «вручную».

    Args:
        finding: Замечание проверки.
        check_id: Идентификатор проверки для сообщения об ошибке.
        kit: Комплект.
        norms: Реестр норм.

    Returns:
        Ссылка на норму и признак «норма регламента при неопределённой редакции».

    Raises:
        UnknownNormError: Ключа нет в реестре действующей редакции.
    """
    inconsistency = NormRef(source="inconsistency", ref=None, quote=None)
    if not finding.norm_key:
        return inconsistency, False
    edition = kit.meta.regulation_edition
    effective = edition or "new"
    norm = norms.get(effective, {}).get(finding.norm_key)
    if norm is None:
        raise UnknownNormError(
            f"Проверка {check_id}: ключа нормы {finding.norm_key} нет в реестре норм "
            f"редакции {effective}."
        )
    if norm.absent:
        return inconsistency, False
    if norm.source != "regulation":
        return NormRef(source=norm.source, ref=norm.ref, quote=norm.quote), False
    ref = NormRef(source="regulation", ref=norm.ref, quote=norm.quote, edition=effective)
    return ref, edition is None
