import json
import re
from collections.abc import Iterator
from pathlib import Path

from auditor.checks.registry import REGISTRY
from auditor.config import ROOT
from auditor.mcp.server import TOOL_NAMES

GUIDE = ROOT / "agent"
START = GUIDE / "START.md"
LINK = re.compile(r"\]\(([^)\s]+)\)")
EXAMPLE_PATH = re.compile(r"`((?:data|tests)/[^`\s]+)`")


def guide_files() -> list[Path]:
    return sorted(GUIDE.rglob("*.md"))


def local_links(path: Path) -> Iterator[Path]:
    for target in LINK.findall(path.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        yield (path.parent / target.split("#")[0]).resolve()


def test_every_guide_link_leads_to_existing_file():
    """Каждая ссылка дерева инструкций ведёт на существующий файл или папку."""
    broken = [
        f"{path.relative_to(ROOT)} -> {target}"
        for path in guide_files()
        for target in local_links(path)
        if not target.exists()
    ]

    assert broken == []


def test_every_guide_file_reachable_from_start():
    """Агент находит любой файл дерева, переходя по ссылкам от agent/START.md."""
    seen = {START.resolve()}
    queue = [START.resolve()]
    while queue:
        for target in local_links(queue.pop()):
            inside = target.is_relative_to(GUIDE.resolve())
            if target.suffix == ".md" and inside and target not in seen:
                seen.add(target)
                queue.append(target)

    assert {path.resolve() for path in guide_files()} == seen


def test_every_registered_check_described():
    """В справочнике проверок есть каждая проверка реестра под её полным идентификатором."""
    text = (GUIDE / "reference" / "checks.md").read_text(encoding="utf-8")

    assert [check_id for check_id in REGISTRY if f"`{check_id}`" not in text] == []


def test_every_server_tool_described():
    """В справочнике MCP-сервера описан каждый инструмент сервера."""
    text = (GUIDE / "reference" / "mcp.md").read_text(encoding="utf-8")

    assert [name for name in TOOL_NAMES if f"`{name}`" not in text] == []


def test_example_paths_exist():
    """Пути из примеров ведут на файлы репозитория; data/original и шаблоны не проверяются."""
    missing = [
        f"{path.relative_to(ROOT)}: {raw}"
        for path in guide_files()
        for raw in EXAMPLE_PATH.findall(path.read_text(encoding="utf-8"))
        if not raw.startswith("data/original")
        and "<" not in raw
        and not (ROOT / raw.rstrip("/")).exists()
    ]

    assert missing == []


def test_guide_has_no_long_dash():
    """Правило текстов проекта: длинное тире не используется."""
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in guide_files()
        if "—" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


def test_root_agents_file_routes_operator_to_start():
    """AGENTS.md в корне отправляет агента-оператора в agent/START.md."""
    assert "agent/START.md" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")


def test_readme_points_to_agent_start():
    """README называет точку входа для работы через ИИ-агента."""
    assert "agent/START.md" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_project_mcp_config_starts_server():
    """.mcp.json в корне запускает сервер auditor командой python -m auditor.mcp."""
    config = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))

    assert config["mcpServers"]["auditor"]["args"][-2:] == ["-m", "auditor.mcp"]


def test_docker_image_carries_guide():
    """Образ копирует agent/: сервер в контейнере отдаёт инструкции как ресурсы."""
    assert "COPY agent ./agent" in (ROOT / "Dockerfile").read_text(encoding="utf-8")
