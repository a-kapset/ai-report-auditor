"""Синтетические проверки сопоставления используют записанные ответы."""

from collections.abc import Sequence

import pytest
from pydantic import BaseModel

from auditor import llm


@pytest.fixture(autouse=True)
def refuse_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """В обычных сценариях модель отказывается от дополнительных связей."""

    def refuse(requests: Sequence[llm.Request]) -> list[BaseModel]:
        return [request.schema.model_validate({"candidate_id": None}) for request in requests]

    monkeypatch.setattr(llm, "ask_all", refuse)
