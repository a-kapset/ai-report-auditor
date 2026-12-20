import json
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.types import TextResourceContents

from auditor.config import ROOT
from auditor.mcp.server import build_server
from auditor.mcp.tools import Workspace

KIT_ERR = "tests/fixtures/kit_err.json"
RULES_ON = "tests/fixtures/rules_on.yaml"

EXPECTED_TOOLS = {
    "audit_environment",
    "check_model",
    "list_kits",
    "assemble_kit",
    "start_audit",
    "audit_status",
    "cancel_audit",
    "list_runs",
    "report_summary",
    "list_findings",
    "get_finding",
    "finding_image",
    "page_text",
    "list_checks",
    "make_rules",
}
"""Инструменты из agent/reference/mcp.md."""


@pytest.fixture
def workspace(tmp_path):
    ws = Workspace(root=ROOT, out=tmp_path / "out")
    yield ws
    ws.shutdown()


def session[T](workspace: Workspace, steps: Callable[[Client], Awaitable[T]]) -> T:
    server = build_server(workspace)

    async def main() -> T:
        async with Client(server) as client:
            return await steps(client)

    return anyio.run(main)


def text(result: Any) -> str:
    return "\n".join(item.text for item in result.content if item.type == "text")


def test_instructions_send_agent_to_start_file(workspace):
    """Инструкция сервера отправляет агента к точке входа agent/START.md."""

    async def steps(client: Client) -> str | None:
        return client.instructions

    instructions = session(workspace, steps) or ""

    assert "agent/START.md" in instructions
    assert "auditor://guide/START.md" in instructions


def test_server_offers_expected_tools(workspace):
    """Сервер даёт ровно эти инструменты, у каждого есть описание для агента."""

    async def steps(client: Client) -> list[Any]:
        return (await client.list_tools()).tools

    tools = session(workspace, steps)

    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert all(tool.description for tool in tools)


def test_guide_files_served_as_resources(workspace):
    """Файлы agent/ доступны агенту без доступа к диску: как ресурсы auditor://guide/…."""

    async def steps(client: Client) -> tuple[set[str], str]:
        listed = {str(item.uri) for item in (await client.list_resources()).resources}
        [content] = (await client.read_resource("auditor://guide/START.md")).contents
        assert isinstance(content, TextResourceContents)
        return listed, content.text

    listed, start = session(workspace, steps)

    assert {"auditor://guide/START.md", "auditor://guide/reference/mcp.md"} <= listed
    assert start == (ROOT / "agent" / "START.md").read_text(encoding="utf-8")


def test_tool_error_reaches_agent_as_text(workspace):
    """Ошибка инструмента доходит до агента текстом, а не трассировкой."""

    async def steps(client: Client) -> Any:
        return await client.call_tool("report_summary", {"run": "nonexistent"})

    result = session(workspace, steps)

    assert result.is_error
    assert "не найден" in text(result)


def test_audit_through_protocol_without_model(workspace):
    """Прогон по kit_err.json через протокол: запуск, ход, одно замечание B01 по счёту."""

    async def steps(client: Client) -> tuple[dict, dict]:
        started = json.loads(
            text(await client.call_tool("start_audit", {"kit": KIT_ERR, "rules": RULES_ON}))
        )
        status: dict = {}
        with anyio.fail_after(120):
            while True:
                result = await client.call_tool("audit_status", {"job_id": started["job_id"]})
                status = json.loads(text(result))
                if status["state"] != "running":
                    break
                await anyio.sleep(0.2)
        listed = await client.call_tool("list_findings", {"run": status["run"]})
        return status, json.loads(text(listed))

    status, listed = session(workspace, steps)

    assert status["state"] == "done"
    [row] = listed["findings"]
    assert (row["check_id"], row["file"]) == ("B01_totals", "invoice.pdf")


def test_finding_image_without_pages_explains_why(workspace):
    """Без изображений страниц (прогон по kit.json без кеша) агент получает причину."""

    async def steps(client: Client) -> Any:
        started = json.loads(
            text(await client.call_tool("start_audit", {"kit": KIT_ERR, "rules": RULES_ON}))
        )
        with anyio.fail_after(120):
            while True:
                result = await client.call_tool("audit_status", {"job_id": started["job_id"]})
                status = json.loads(text(result))
                if status["state"] != "running":
                    break
                await anyio.sleep(0.2)
        listed = json.loads(text(await client.call_tool("list_findings", {"run": status["run"]})))
        finding_id = listed["findings"][0]["id"]
        return await client.call_tool(
            "finding_image", {"run": status["run"], "finding_id": finding_id}
        )

    result = session(workspace, steps)

    assert result.is_error
    assert "изображени" in text(result)
