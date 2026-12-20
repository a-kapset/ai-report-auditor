import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from auditor.config import ROOT
from auditor.mcp.tools import Workspace, server_location

PROBE_ANSWER = {"total": 3000, "currency": "RUB"}
"""Ответ модели на пробный вопрос `auditor.llm`: «Всего к оплате: 3 000,00 руб.»."""


@dataclass
class FakeModelServer:
    """OpenAI-совместимый сервер без авторизации, как vLLM в сети компании."""

    url: str
    requests: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def model_server() -> Iterator[FakeModelServer]:
    fake = FakeModelServer(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.requests.append(
                {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
            )
            answer = {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": json.dumps(PROBE_ANSWER)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_PROVIDER", "")
    monkeypatch.setenv("LLM_MODEL", "corp-qwen")
    workspace = Workspace(root=ROOT, out=tmp_path / "out")
    yield workspace
    workspace.shutdown()


@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("https://openrouter.ai/api/v1", "external"),
        ("http://llm:8000/v1", "local"),
        ("http://127.0.0.1:8000/v1", "local"),
        ("http://10.0.0.5:4000/v1", "private_network"),
        ("http://192.168.1.20:8000/v1", "private_network"),
        ("http://100.100.1.2:4000/v1", "private_network"),
        ("https://llm.example.com/v1", "unknown"),
        ("", "unknown"),
    ],
)
def test_server_location_by_address(url, location):
    """Расположение сервера модели по адресу: облако, эта машина, сеть компании или неизвестно.

    10.0.0.0/8 и 192.168.0.0/16 частные сети (RFC 1918), 100.64.0.0/10 общая сеть
    провайдеров и VPN (RFC 6598): такой адрес не выходит в интернет.
    """
    assert server_location(url) == location


def test_corporate_server_without_key_gives_no_warning(ws, monkeypatch):
    """Сервер компании в VPN без авторизации: ключ не задан, и это не ошибка."""
    monkeypatch.setenv("LLM_BASE_URL", "http://10.0.0.5:4000/v1")

    env = ws.environment()

    assert env["model"]["location"] == "private_network"
    assert env["model"]["key_set"] is False
    assert env["warnings"] == []


def test_pinned_provider_outside_openrouter_warned(ws, monkeypatch):
    """Закрепление провайдера OpenRouter при сервере LiteLLM компании даёт предупреждение."""
    monkeypatch.setenv("LLM_BASE_URL", "http://10.0.0.5:4000/v1")
    monkeypatch.setenv("LLM_PROVIDER", '{"only": ["coreweave/fp8"], "allow_fallbacks": false}')

    [warning] = ws.environment()["warnings"]

    assert "LLM_PROVIDER" in warning


def test_model_check_passes_on_server_without_key(ws, monkeypatch, model_server):
    """Пробный запрос к серверу без авторизации проходит при пустом ключе и называет модель."""
    monkeypatch.setenv("LLM_BASE_URL", model_server.url)

    result = ws.check_model()

    assert result["ok"] is True, result
    assert json.loads(result["answer"]) == PROBE_ANSWER
    [request] = model_server.requests
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["model"] == "corp-qwen"
    assert "provider" not in request["body"]


def test_model_check_reports_unreachable_server(ws, monkeypatch):
    """Сервер не отвечает, например VPN не подключён: проверка возвращает текст ошибки."""
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")

    result = ws.check_model()

    assert result["ok"] is False
    assert "недоступен" in result["error"]
    assert result["location"] == "local"
