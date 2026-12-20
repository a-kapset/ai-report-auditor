"""Сценарии выбора из ограниченного множества подтверждённых кандидатов."""

import json
from collections.abc import Sequence

import pytest
from pydantic import BaseModel

from auditor import llm, match
from tests.match.test_row_matching import rows_kit

_SOURCE = "Оформление стенда S"
_CANDIDATES = ((None, "Отделка выставочной стойки S"), (None, "Подготовка декораций S"))


@pytest.mark.parametrize("outcome", ["allowed", "refusal", "foreign", "conflict", "error"])
def test_model_may_only_choose_a_compatible_candidate(
    outcome: str, monkeypatch: pytest.MonkeyPatch
):
    """Допустимый ID связывает строку, отказ и посторонний ID сохраняют отказ."""
    kit = rows_kit((None, _SOURCE), *_CANDIDATES, (None, "Отделка выставочной стойки M"))
    chosen, other, incompatible = (item.id for item in kit.work_items)
    answers = {
        "allowed": chosen,
        "refusal": None,
        "foreign": "synthetic:outside",
        "conflict": incompatible,
    }
    seen = []

    def reply(requests: Sequence[llm.Request]) -> list[BaseModel]:
        [request] = requests
        seen.append(request.user)
        encoded = json.loads(request.user)
        assert {item["id"] for item in encoded["candidates"]} == {chosen, other}
        if outcome == "error":
            raise llm.LLMError("Учебный сбой клиента")
        return [request.schema.model_validate({"candidate_id": answers[outcome]})]

    monkeypatch.setattr(llm, "ask_all", reply)
    for items in (kit.work_items, list(reversed(kit.work_items))):
        links = match.link(kit.model_copy(update={"work_items": items}))
        if outcome == "allowed":
            [link] = links
            assert (link.left_id, link.right_id, link.method) == (chosen, kit.act_rows[0].id, "llm")
        else:
            assert links == []
    assert len(seen) == 2 and seen[0] == seen[1]


@pytest.mark.parametrize("case", ["exact", "lexical", "identical", "different_number", "conflict"])
def test_model_is_not_called_without_a_distinguishable_choice(
    case: str, monkeypatch: pytest.MonkeyPatch
):
    """Определённые и заведомо несовместимые случаи не передаются модели."""
    source, candidates = {
        "exact": (("1", _SOURCE), (("1", "Отделка S"), ("2", _SOURCE))),
        "lexical": ((None, _SOURCE), ((None, _SOURCE), *_CANDIDATES)),
        "identical": ((None, _SOURCE), ((_CANDIDATES[0]), (_CANDIDATES[0]))),
        "different_number": (("1", _SOURCE), (("2", _SOURCE), (None, _SOURCE))),
        "conflict": ((None, _SOURCE), ((None, "Отделка M"), (None, "Ремонт M"))),
    }[case]

    def unexpected(requests: Sequence[llm.Request]) -> list[BaseModel]:
        pytest.fail(f"Неожиданные запросы к модели: {len(requests)}")

    monkeypatch.setattr(llm, "ask_all", unexpected)
    links = match.link(rows_kit(source, *candidates))
    assert len(links) == int(case in {"exact", "lexical"})
