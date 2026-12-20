import asyncio
import base64
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from auditor import llm
from auditor.config import Settings
from auditor.llm import LLMClient, LLMError, Request, cache_key

PROVIDER = {"only": ["coreweave/fp8"], "allow_fallbacks": False}


class Answer(BaseModel):
    total: int


class Other(BaseModel):
    amount: int


def completion(content: str, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
    }


@dataclass
class Server:
    """Сервер модели на подменённом транспорте: отдаёт ответы по очереди и запоминает запросы."""

    replies: list[Any] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    delay: float = 0.0
    in_flight: int = 0
    max_in_flight: int = 0

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            reply = self.replies.pop(0) if self.replies else '{"total": 0}'
            if callable(reply):
                reply = reply(body)
            if isinstance(reply, httpx2.Response):
                return reply
            return httpx2.Response(200, json=completion(reply))
        finally:
            self.in_flight -= 1

    @property
    def calls(self) -> int:
        return len(self.bodies)


def settings(tmp_path: Path, **fields: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_base_url": "http://llm.test/v1",
        "llm_api_key": "test-key",
        "llm_model": "qwen/test",
        "llm_provider": PROVIDER,
        "llm_concurrency": 4,
        "llm_cache": True,
        "cache_dir": tmp_path / "cache",
    }
    return Settings(**(values | fields))


def client(tmp_path: Path, server: Server, **fields: Any) -> LLMClient:
    transport = httpx2.MockTransport(server)
    return LLMClient(settings(tmp_path, **fields), transport=transport, max_retries=0)


def ask(target: LLMClient, user: str = "Найди итог.", **kwargs: Any) -> Any:
    return asyncio.run(target.ask(Answer, "Ты извлекаешь данные.", user, tag="test", **kwargs))


# --- Ответ и повторы ---


def test_schema_response_returned_as_object(tmp_path):
    """Ответ по схеме возвращается объектом."""
    server = Server(replies=['{"total": 5}'])

    assert ask(client(tmp_path, server)) == Answer(total=5)


def test_broken_json_leads_to_retry_with_error_text(tmp_path):
    """Битый JSON приводит к повтору с текстом ошибки."""
    server = Server(replies=['{"total": ', '{"total": 5}'])

    result = ask(client(tmp_path, server))

    assert result == Answer(total=5)
    assert server.calls == 2
    assert "не прошёл проверку" in server.bodies[1]["messages"][-1]["content"]


def test_off_schema_response_leads_to_retry(tmp_path):
    """Ответ не по схеме приводит к повтору."""
    server = Server(replies=['{"sum": 5}', '{"total": 5}'])

    assert ask(client(tmp_path, server)) == Answer(total=5)
    assert server.calls == 2


def test_error_after_three_failed_attempts(tmp_path):
    """После трёх неудачных попыток возвращается ошибка."""
    server = Server(replies=["нет", "нет", "нет", '{"total": 5}'])

    with pytest.raises(LLMError, match="3"):
        ask(client(tmp_path, server))
    assert server.calls == 3


def truncated(content: str) -> httpx2.Response:
    """Ответ, оборванный по лимиту токенов, как при петле пробелов."""
    return httpx2.Response(200, json=completion(content, finish_reason="length"))


def test_every_request_has_token_limit(tmp_path):
    """В каждом запросе передан потолок длины ответа."""
    server = Server(replies=['{"total": 5}'])

    ask(client(tmp_path, server))

    assert server.bodies[0]["max_tokens"] == llm.client.MAX_TOKENS


def test_truncated_text_answer_repeated_with_strict_schema(tmp_path):
    """Ответ, оборванный повтором списка в текстовом режиме, запрашивается по строгой схеме."""
    server = Server(replies=[truncated('{"total": [1, 1, 1, 1'), '{"total": 5}'])

    result = ask(client(tmp_path, server))

    assert result == Answer(total=5)
    assert "response_format" not in server.bodies[0]
    assert server.bodies[1]["response_format"]["type"] == "json_schema"
    assert [m["role"] for m in server.bodies[1]["messages"]] == ["system", "user"]


def test_truncated_answer_repeated_with_schema_in_text(tmp_path, monkeypatch):
    """Ответ, оборванный петлёй пробелов на строгой схеме, запрашивается со схемой в тексте."""
    monkeypatch.setattr(llm.client, "SCHEMA_MODE", "response_format")
    server = Server(replies=[truncated('{"total":' + " " * 500), '{"total": 5}'])
    journal = tmp_path / "calls.jsonl"
    target = LLMClient(
        settings(tmp_path), transport=httpx2.MockTransport(server), max_retries=0, journal=journal
    )

    result = asyncio.run(target.ask(Answer, "Ты извлекаешь данные.", "u", tag="loop"))

    assert result == Answer(total=5)
    assert server.calls == 2
    second = server.bodies[1]
    assert "response_format" not in second
    assert '"total"' in second["messages"][0]["content"]
    assert [m["role"] for m in second["messages"]] == ["system", "user"]
    record = json.loads(journal.read_text(encoding="utf-8").splitlines()[-1])
    assert record["schema_mode"] == "text_after_length"
    assert record["attempts"] == 1


def test_other_mode_after_truncation_does_not_switch_client(tmp_path):
    """Повтор в другом режиме не меняет режим следующих запросов."""
    server = Server(replies=[truncated('{"total": [1, 1'), '{"total": 5}', '{"total": 6}'])
    target = client(tmp_path, server)

    ask(target, "первый")
    ask(target, "второй")

    assert "response_format" in server.bodies[1]
    assert "response_format" not in server.bodies[2]


def test_truncated_answers_in_both_modes_give_error(tmp_path):
    """Если обрываются оба режима во всех попытках, клиент сообщает ошибку, а не висит."""
    loop = '{"total":' + " " * 50
    server = Server(replies=[truncated(loop) for _ in range(10)])

    with pytest.raises(LLMError, match="3"):
        ask(client(tmp_path, server))
    assert server.calls == 6


def test_long_invalid_answer_shortened_in_retry(tmp_path):
    """Длинный неверный ответ возвращается модели в повторе укороченным."""
    long_answer = '{"total": "' + "x" * 10000
    server = Server(replies=[long_answer, '{"total": 5}'])

    ask(client(tmp_path, server))

    returned = server.bodies[1]["messages"][-2]
    assert returned["role"] == "assistant"
    assert len(returned["content"]) <= llm.client.FEEDBACK_CHARS + 20
    assert returned["content"].endswith("[ответ обрезан]")


def test_silent_server_gives_error_after_timeout(tmp_path, monkeypatch):
    """Сервер, который не отвечает, останавливает запрос по таймауту, а не вешает прогон."""
    monkeypatch.setattr(llm.client, "REQUEST_TIMEOUT", 0.05)
    server = Server(replies=['{"total": 5}'], delay=1.0)

    with pytest.raises(LLMError, match="не ответил"):
        ask(client(tmp_path, server))


# --- Кеш ---


def test_repeated_same_request_taken_from_cache(tmp_path):
    """Повторный одинаковый запрос берётся из кеша."""
    server = Server(replies=['{"total": 5}', '{"total": 6}'])
    target = client(tmp_path, server)

    first, second = ask(target), ask(target)

    assert first == second == Answer(total=5)
    assert server.calls == 1


def test_cache_survives_new_client(tmp_path):
    """Кеш переживает новый клиент."""
    server = Server(replies=['{"total": 5}', '{"total": 6}'])

    ask(client(tmp_path, server))

    assert ask(client(tmp_path, server)) == Answer(total=5)
    assert server.calls == 1


def test_with_llm_cache_off_request_goes_to_server(tmp_path):
    """При llm_cache_off запрос идёт к серверу."""
    server = Server(replies=['{"total": 5}', '{"total": 6}'])
    target = client(tmp_path, server, llm_cache=False)

    first, second = ask(target), ask(target)

    assert (first.total, second.total) == (5, 6)
    assert server.calls == 2


BASE: dict[str, Any] = {
    "model": "qwen/test",
    "provider": PROVIDER,
    "system": "Ты извлекаешь данные.",
    "user": "Найди итог.",
    "schema": Answer,
    "images": [b"png-1"],
}


@pytest.mark.parametrize(
    "change",
    [
        {"model": "qwen/other"},
        {"provider": {"only": ["other/fp8"], "allow_fallbacks": False}},
        {"provider": None},
        {"system": "Другая инструкция."},
        {"user": "Другой вопрос."},
        {"schema": Other},
        {"images": [b"png-2"]},
        {"images": []},
        {"schema_mode": "response_format"},
    ],
    ids=[
        "модель",
        "провайдер",
        "без провайдера",
        "system",
        "user",
        "схема",
        "изображение",
        "без изображений",
        "режим схемы",
    ],
)
def test_input_change_changes_cache_key(change):
    """Смена входа меняет ключ кеша."""
    assert cache_key(**(BASE | change)) != cache_key(**BASE)


def test_same_input_gives_same_cache_key():
    """Одинаковый вход даёт одинаковый ключ кеша."""
    assert cache_key(**BASE) == cache_key(**dict(BASE))


# --- Запрос ---


def test_pinned_provider_schema_passed_reasoning_off(tmp_path):
    """Провайдер закреплён, схема передана, рассуждение выключено."""
    server = Server(replies=['{"total": 5}'])

    ask(client(tmp_path, server))

    body = server.bodies[0]
    assert body["model"] == "qwen/test"
    assert body["provider"] == PROVIDER
    assert body["reasoning"] == {"enabled": False}
    assert body["temperature"] == 0
    assert "response_format" not in body
    assert '"total"' in body["messages"][0]["content"]


def test_strict_schema_mode_passes_response_format(tmp_path, monkeypatch):
    """В режиме строгой схемы схема передаётся в response_format."""
    monkeypatch.setattr(llm.client, "SCHEMA_MODE", "response_format")
    server = Server(replies=['{"total": 5}'])

    ask(client(tmp_path, server))

    body = server.bodies[0]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == Answer.model_json_schema()


def test_without_provider_pin_reasoning_disabled_by_template(tmp_path):
    """Без закрепления провайдера рассуждение выключается шаблоном."""
    server = Server(replies=['{"total": 5}'])

    ask(client(tmp_path, server, llm_provider=None))

    body = server.bodies[0]
    assert "provider" not in body
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_images_passed_in_input(tmp_path):
    """Изображения передаются во входе."""
    image = tmp_path / "page.png"
    image.write_bytes(b"\x89PNG fake")
    server = Server(replies=['{"total": 5}'])

    ask(client(tmp_path, server), images=[image])

    parts = server.bodies[0]["messages"][-1]["content"]
    urls = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
    assert urls == ["data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()]


# --- Сервер без схемы и ошибки сервера ---


def test_server_without_schema_support_gets_json_in_text(tmp_path, monkeypatch):
    """Сервер без поддержки схемы получает JSON в тексте."""
    monkeypatch.setattr(llm.client, "SCHEMA_MODE", "response_format")
    unsupported = httpx2.Response(
        400, json={"error": {"message": "response_format json_schema is not supported"}}
    )
    server = Server(replies=[unsupported, '```json\n{"total": 5}\n```'])

    result = ask(client(tmp_path, server))

    assert result == Answer(total=5)
    second = server.bodies[1]
    assert "response_format" not in second
    assert '"total"' in second["messages"][0]["content"]


def test_unavailable_pinned_provider_gives_clear_error(tmp_path):
    """Недоступный закреплённый провайдер даёт понятную ошибку."""
    missing = httpx2.Response(404, json={"error": {"message": "No endpoints found for provider"}})
    server = Server(replies=[missing])

    with pytest.raises(LLMError, match="LLM_PROVIDER"):
        ask(client(tmp_path, server))


def test_invalid_key_named_in_error(tmp_path):
    """Неверный ключ назван в ошибке."""
    server = Server(replies=[httpx2.Response(401, json={"error": {"message": "bad key"}})])

    with pytest.raises(LLMError, match="LLM_API_KEY"):
        ask(client(tmp_path, server))


# --- Параллельные запросы ---


def requests(count: int) -> list[Request]:
    return [
        Request(Answer, "Ты извлекаешь данные.", f"Номер {n}", tag=f"t{n}") for n in range(count)
    ]


def echo_number(body: dict[str, Any]) -> str:
    number = int(body["messages"][-1]["content"][0]["text"].split()[-1])
    return json.dumps({"total": number})


def test_ask_all_returns_responses_in_request_order(tmp_path):
    """ask_all возвращает ответы в порядке запросов."""
    server = Server(replies=[echo_number] * 5, delay=0.01)

    answers = client(tmp_path, server).ask_all(requests(5))

    assert [answer.total for answer in answers] == [0, 1, 2, 3, 4]


def test_concurrent_requests_not_above_llm_concurrency(tmp_path):
    """Одновременных запросов не больше llm_concurrency."""
    server = Server(replies=[echo_number] * 6, delay=0.02)

    client(tmp_path, server, llm_concurrency=2).ask_all(requests(6))

    assert server.max_in_flight == 2


def test_module_ask_all_and_ask_use_given_client(tmp_path):
    """Модульные ask_all и ask работают через заданный клиент."""
    server = Server(replies=[echo_number] * 3)
    llm.set_client(client(tmp_path, server))
    try:
        answers = llm.ask_all(requests(2))
        single = asyncio.run(llm.ask(Answer, "Ты извлекаешь данные.", "Номер 7", tag="t7"))
    finally:
        llm.set_client(None)

    assert [answer.total for answer in answers] == [0, 1]
    assert single == Answer(total=7)


# --- Журнал ---


def test_journal_records_every_call_and_cache_hit(tmp_path):
    """Журнал пишет каждый вызов и попадание в кеш."""
    server = Server(replies=['{"total": 5}'])
    journal = tmp_path / "calls.jsonl"
    target = LLMClient(
        settings(tmp_path), transport=httpx2.MockTransport(server), max_retries=0, journal=journal
    )

    asyncio.run(target.ask(Answer, "s", "u", tag="first"))
    asyncio.run(target.ask(Answer, "s", "u", tag="second"))

    records = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert [(r["tag"], r["cache_hit"]) for r in records] == [("first", False), ("second", True)]
    assert records[0]["model"] == "qwen/test"
    assert records[0]["attempts"] == 1


def journal_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def journaled(tmp_path: Path, server: Server) -> tuple[LLMClient, Path]:
    journal = tmp_path / "calls.jsonl"
    target = LLMClient(
        settings(tmp_path), transport=httpx2.MockTransport(server), max_retries=0, journal=journal
    )
    return target, journal


def test_truncated_valid_json_not_accepted_or_cached(tmp_path):
    """Оборванный ответ не принимается и не кешируется, даже если JSON случайно цел."""
    server = Server(replies=[truncated('{"total": 1}'), truncated('{"total": 2}'), '{"total": 5}'])
    target, _ = journaled(tmp_path, server)

    assert asyncio.run(target.ask(Answer, "s", "u", tag="t")) == Answer(total=5)
    assert server.calls == 3
    assert asyncio.run(target.ask(Answer, "s", "u", tag="t")) == Answer(total=5)
    assert server.calls == 3


def test_journal_sums_tokens_of_both_modes(tmp_path):
    """При повторе в другом режиме журнал учитывает токены обоих запросов."""
    server = Server(replies=[truncated('{"total": [1, 1'), '{"total": 5}'])
    target, journal = journaled(tmp_path, server)

    asyncio.run(target.ask(Answer, "s", "u", tag="t"))

    (record,) = journal_records(journal)
    assert record["prompt_tokens"] == 20
    assert record["completion_tokens"] == 6
    assert record["schema_mode"] == "response_format_after_length"


def test_journal_mode_when_server_rejects_strict_schema(tmp_path):
    """Если сервер отверг строгую схему в повторе, журнал пишет текстовый режим."""
    unsupported = httpx2.Response(
        400, json={"error": {"message": "response_format json_schema is not supported"}}
    )
    server = Server(replies=[truncated('{"total": [1, 1'), unsupported, '{"total": 5}'])
    target, journal = journaled(tmp_path, server)

    asyncio.run(target.ask(Answer, "s", "u", tag="t"))

    (record,) = journal_records(journal)
    assert record["schema_mode"] == "text_after_length"


def test_timeout_written_to_journal(tmp_path, monkeypatch):
    """Таймаут сервера попадает в журнал с ошибкой."""
    monkeypatch.setattr(llm.client, "REQUEST_TIMEOUT", 0.05)
    server = Server(replies=['{"total": 5}'], delay=1.0)
    target, journal = journaled(tmp_path, server)

    with pytest.raises(LLMError):
        asyncio.run(target.ask(Answer, "s", "u", tag="slow"))

    (record,) = journal_records(journal)
    assert record["tag"] == "slow"
    assert "не ответил" in record["error"]
