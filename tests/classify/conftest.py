"""Подмена модели для всех тестов классификации."""

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from auditor import llm


@pytest.fixture(autouse=True)
def model(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[Any]]:
    """Подменяет `llm.ask_all` во всех тестах: без записанных ответов вызов модели падает.

    Возвращает функцию `answer(*kinds)`: она записывает ответы модели по порядку
    запросов и возвращает список, в котором копятся запросы.
    """
    queue: list[str] = []
    requests: list[llm.Request] = []

    def fake(batch: Sequence[llm.Request]) -> list[Any]:
        requests.extend(batch)
        if len(queue) < len(batch):
            raise AssertionError("модель не должна вызываться")
        return [batch_item.schema.model_validate({"kind": queue.pop(0)}) for batch_item in batch]

    monkeypatch.setattr(llm, "ask_all", fake)

    def answer(*kinds: str) -> list[llm.Request]:
        queue.extend(kinds)
        return requests

    return answer
