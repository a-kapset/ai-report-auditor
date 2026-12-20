"""Замечание и отчёт прогона.

Классы повторяют раздел 5 `docs/architecture.md`, подраздел «Замечание».
Проверка возвращает замечание с незаполненными полями реестра: модель это
допускает. Готовое замечание реестр проверяет функцией `validate_ready`.
"""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, model_validator

from auditor.models.source import Evidence


class Compared(BaseModel):
    """Одна сторона сравнения.

    `value`, равное `None`, означает «не найдено». `entity_id` хранит ID
    сущности, из которой взята сторона, для расчёта отпечатка замечания.
    """

    label: str
    value: str | None
    evidence: Evidence | None
    entity_id: str | None = None


class NormRef(BaseModel):
    """Норма, на которой основано замечание.

    Редакцию регламента `edition` отчёт показывает рядом с пунктом.
    """

    source: Literal["regulation", "contract", "recommendations", "inconsistency"]
    ref: str | None
    quote: str | None
    edition: Literal["old", "new"] | None = None


class SkippedCheck(BaseModel):
    """Пропущенная проверка и причина: «нет счёта», «период комплекта не определён»."""

    check_id: str
    reason: str


class Finding(BaseModel):
    """Замечание в манере комментария проверяющего.

    Проверка заполняет `message`, `compared`, `confidence` и `norm_key`.
    Первым в `compared` идёт место ошибки в отчётном пакете. Реестр подставляет
    `id`, `type`, `severity`, `bucket`, шаблон `recommendation` и `norm`.

    При создании модель отклоняет замечание без единого основания и
    замечание-противоречие с одной стороной. Остальные условия готового
    замечания проверяет `validate_ready`.
    """

    id: str = ""
    check_id: str
    type: Literal["A", "B", "C", "D", "E", "F", "G", "H", "I", "J"] | None = None
    message: str
    recommendation: str = ""
    severity: Literal["high", "medium", "low"] | None = None
    bucket: Literal["findings", "manual"] | None = None
    confidence: float
    compared: list[Compared]
    norm_key: str | None = None
    norm: NormRef | None = None

    @model_validator(mode="after")
    def _grounded(self) -> Self:
        """Отклоняет замечание без основания и противоречие с одной стороной.

        Returns:
            То же замечание.

        Raises:
            ValueError: Ни у одной стороны нет `evidence` или у противоречия меньше двух сторон.
        """
        problem = _evidence_problem(self) or _inconsistency_problem(self)
        if problem:
            raise ValueError(problem)
        return self


class Report(BaseModel):
    """Отчёт прогона: оба списка замечаний, записи silent, пропуски и время по стадиям.

    Списки «Замечания» и «Проверить вручную» лежат в `findings` и различаются
    полем `bucket`. Записи режима silent в HTML и CSV не выводятся.
    `timings` хранит секунды по стадиям.
    """

    kit_id: str
    created_at: datetime
    model: str
    findings: list[Finding]
    silent: list[Finding] = []
    skipped: list[SkippedCheck]
    timings: dict[str, float]


def validate_ready(finding: Finding) -> list[str]:
    """Проверяет готовое замечание перед отчётом.

    Готово замечание, у которого заполнены `id`, `type`, `severity`, `bucket`
    и `norm`, есть хотя бы одна сторона с основанием, а у противоречия
    (`norm.source == "inconsistency"`) не меньше двух сторон. Вторая сторона
    может быть «не найдено». Функция не меняет модель: реестр подставляет поля
    через `model_copy`, без валидации, поэтому условия проверяются заново.

    Args:
        finding: Замечание после реестра.

    Returns:
        Нарушения по одному на строку; пустой список, если замечание готово.
    """
    problems = [f"не заполнено поле {name}" for name in _EMPTY if not getattr(finding, name)]
    problems.extend(p for p in (_evidence_problem(finding), _inconsistency_problem(finding)) if p)
    return problems


_EMPTY = ("id", "type", "severity", "bucket", "norm")
"""Поля, которые заполняет реестр."""


def _evidence_problem(finding: Finding) -> str | None:
    """Проверяет, что у замечания есть хотя бы одно основание.

    Args:
        finding: Замечание.

    Returns:
        Текст нарушения или `None`.
    """
    if any(side.evidence is not None for side in finding.compared):
        return None
    return "ни у одной стороны сравнения нет основания evidence"


def _inconsistency_problem(finding: Finding) -> str | None:
    """Проверяет, что у противоречия сведений две стороны.

    Args:
        finding: Замечание.

    Returns:
        Текст нарушения или `None`.
    """
    if finding.norm is not None and finding.norm.source == "inconsistency":
        if len(finding.compared) < 2:
            return "у противоречия сведений меньше двух сторон сравнения"
    return None
