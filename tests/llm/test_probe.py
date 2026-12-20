import httpx2

from auditor import llm
from auditor.config import Settings
from auditor.llm.__main__ import Probe, main


def client(tmp_path, reply: httpx2.Response) -> llm.LLMClient:
    settings = Settings(llm_model="qwen/test", cache_dir=tmp_path, llm_cache=False)
    return llm.LLMClient(
        settings, transport=httpx2.MockTransport(lambda request: reply), max_retries=0
    )


def completion(content: str) -> httpx2.Response:
    message = {"role": "assistant", "content": content}
    choice = {"index": 0, "finish_reason": "stop", "message": message}
    return httpx2.Response(
        200,
        json={
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [choice],
        },
    )


def test_probe_request_prints_schema_response(tmp_path, capsys):
    """Пробный запрос печатает ответ по схеме."""
    llm.set_client(client(tmp_path, completion('{"total": 3000, "currency": "RUB"}')))
    try:
        code = main()
    finally:
        llm.set_client(None)

    assert code == 0
    assert Probe.model_validate_json(capsys.readouterr().out) == Probe(total=3000, currency="RUB")


def test_server_error_gives_code_1_and_error_text(tmp_path, capsys):
    """Ошибка сервера даёт код 1 и текст ошибки."""
    llm.set_client(client(tmp_path, httpx2.Response(401, json={"error": {"message": "bad key"}})))
    try:
        code = main()
    finally:
        llm.set_client(None)

    assert code == 1
    assert "LLM_API_KEY" in capsys.readouterr().err
