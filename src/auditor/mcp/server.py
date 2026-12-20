"""MCP-сервер ai-auditor: инструменты и инструкции для ИИ-агента-оператора.

Запуск: `uv run python -m auditor.mcp`, транспорт stdio. Сервер оборачивает
функции `tools.Workspace`, отдаёт файлы `agent/` как ресурсы
`auditor://guide/<путь>` и в инструкции отправляет агента к точке входа
`agent/START.md`. Описания инструментов агент видит в их docstrings.
"""

import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from auditor.config import ROOT
from auditor.mcp.tools import ToolInputError, Workspace

GUIDE_DIR = ROOT / "agent"
"""Дерево инструкций агента-оператора."""

GUIDE_URI = "auditor://guide/"
"""Начало адреса ресурса с файлом инструкции."""

INSTRUCTIONS = """\
Сервер системы ai-auditor. Система делает первичную проверку отчётного комплекта
подрядчика: договора с ТЗ и калькуляцией, акта или УПД, счёта, содержательного и
финансового отчётов в PDF. Ты работаешь оператором системы для пользователя:
принимаешь его запросы, запускаешь проверки и объясняешь результат.

До первого запроса прочитай точку входа agent/START.md, она же ресурс
auditor://guide/START.md. В ней правила работы и ссылки на сценарии и справочники.
Начни сеанс с инструмента audit_environment; перед первым полным прогоном проверь
связь с моделью инструментом check_model.
"""
"""Инструкция сервера: её получает агент при подключении."""

TOOL_NAMES = (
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
)
"""Инструменты сервера; каждый описан в agent/reference/mcp.md."""


def build_server(workspace: Workspace | None = None) -> MCPServer:
    """Собирает сервер с инструментами над папкой проекта и ресурсами инструкций.

    Args:
        workspace: Папка проекта и каталог вывода; без неё корень репозитория и `out/`.

    Returns:
        Сервер, готовый к запуску `run()`.
    """
    ws = workspace or Workspace(ROOT, ROOT / "out")
    server = MCPServer("auditor", title="AI-аудитор отчётности", instructions=INSTRUCTIONS)

    @server.tool()
    def audit_environment() -> dict[str, Any]:
        """Окружение системы: сервер модели и где он работает, задан ли ключ, данные, прогоны.

        Вызови в начале сеанса. `model.location`: `local` (эта машина), `private_network`
        (сервер компании в корпоративной сети или VPN, например LiteLLM или vLLM по http),
        `external` (облако), `unknown` (спроси пользователя). Пустой ключ не ошибка:
        серверу без авторизации он не нужен. `warnings` называет настройки, с которыми
        прогон не пройдёт. Связь с моделью проверяет check_model.
        """
        return _call(ws.environment)

    @server.tool()
    def check_model() -> dict[str, Any]:
        """Пробный запрос к модели системы в обход кеша: доступен ли сервер, принят ли ключ.

        Вызови перед первым полным прогоном сеанса: ошибка сети, VPN или ключа видна
        за секунды, а не после разбора комплекта. Облачный сервер берёт плату за один
        короткий вопрос. Ответ: ok, сервер, расположение, модель, время, ответ или ошибка.
        """
        return _call(ws.check_model)

    @server.tool()
    def list_kits(folder: str = "data") -> dict[str, Any]:
        """Папки с PDF внутри проекта: кандидаты в комплекты, с числом страниц.

        Сгенерированные комплекты лежат в data/synthetic/ и готовы к проверке
        (`gold: true` значит, что рядом лежит эталон внесённых ошибок). У документов
        заказчика в data/original/ договор и пакет лежат отдельно: собери комплект
        инструментом assemble_kit.

        Args:
            folder: Папка поиска от корня проекта, по умолчанию data.
        """
        return _call(ws.list_kits, folder)

    @server.tool()
    def assemble_kit(name: str, sources: list[str]) -> dict[str, Any]:
        """Собирает комплект в out/kits/<name>/ из договора, допсоглашений и папки пакета.

        Файлы копируются, исходные папки не меняются. Папка с тем же именем пересоздаётся.

        Args:
            name: Имя комплекта: буквы, цифры, «_», «-», «.».
            sources: Пути PDF и папок от корня проекта.
        """
        return _call(ws.assemble_kit, name, sources)

    @server.tool()
    def start_audit(kit: str, rules: str | None = None, label: str | None = None) -> dict[str, Any]:
        """Запускает проверку и сразу возвращает job_id; ход и итог даёт audit_status.

        Папка с PDF даёт полный прогон: вызывает модель, нужен ключ, идёт минуты
        (сгенерированный комплект около минуты, пакет заказчика с OCR десятки минут).
        Файл kit.json готового прогона даёт только проверки и отчёт за секунды, без модели.
        Одновременно идёт один прогон.

        Args:
            kit: Папка комплекта или kit.json, путь от корня проекта.
            rules: Файл настроек вместо rules/rules.yaml, например копия из make_rules.
            label: Подпапка out/ для результата, чтобы не перезаписать прошлый прогон.
        """
        return _call(ws.start_audit, kit, rules, label)

    @server.tool()
    def audit_status(job_id: str | None = None) -> dict[str, Any]:
        """Состояние прогона: running, done, failed или cancelled; стадии с временем.

        У готового прогона есть путь результата `run` и число записей по спискам.
        Опрашивай не чаще раза в несколько секунд.

        Args:
            job_id: Номер из start_audit; без него последний прогон сеанса.
        """
        return _call(ws.audit_status, job_id)

    @server.tool()
    def cancel_audit(job_id: str | None = None) -> dict[str, Any]:
        """Останавливает идущий прогон по просьбе пользователя.

        Args:
            job_id: Номер из start_audit; без него последний прогон сеанса.
        """
        return _call(ws.cancel_audit, job_id)

    @server.tool()
    def list_runs() -> dict[str, Any]:
        """Готовые прогоны в out/, новые первыми: путь, комплект, время, число записей."""
        return _call(ws.list_runs)

    @server.tool()
    def report_summary(run: str) -> dict[str, Any]:
        """Сводка прогона: записи по спискам, проверкам и критичности, файлы, пропуски.

        Списки: findings («Замечания»), manual («Проверить вручную»), silent
        (проверки в режиме silent, в отчёт не идут). `skipped` называет проверки,
        которые не выполнены, и причину.

        Args:
            run: Путь папки прогона из audit_status или list_runs, либо kit_id.
        """
        return _call(ws.report_summary, run)

    @server.tool()
    def list_findings(
        run: str,
        bucket: str | None = None,
        check_id: str | None = None,
        severity: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Краткий список записей: идентификатор, проверка, текст, файл и страница основания.

        Без bucket выводятся оба списка отчёта, записи silent только по bucket="silent".

        Args:
            run: Путь папки прогона или kit_id.
            bucket: findings, manual или silent.
            check_id: Проверка: B01_totals или B01.
            severity: high, medium или low.
            offset: Сколько записей пропустить.
            limit: Сколько записей вернуть, не больше 200.
        """
        return _call(ws.list_findings, run, bucket, check_id, severity, offset, limit)

    @server.tool()
    def get_finding(run: str, finding_id: str) -> dict[str, Any]:
        """Запись целиком: стороны сравнения с файлом, страницей и цитатой, норма, рекомендация.

        Args:
            run: Путь папки прогона или kit_id.
            finding_id: Идентификатор из list_findings.
        """
        return _call(ws.get_finding, run, finding_id)

    @server.tool()
    def finding_image(run: str, finding_id: str, index: int = 0) -> Image:
        """Изображение страницы с рамкой вокруг основания записи: сверь цитату глазами.

        Args:
            run: Путь папки прогона или kit_id.
            finding_id: Идентификатор из list_findings.
            index: Номер изображения записи с 0, если сторон сравнения несколько.
        """
        images = _call(ws.finding_images, run, finding_id)
        if not 0 <= index < len(images):
            raise ToolError(
                f"У записи {finding_id} изображений {len(images)}: номер {index} вне них."
            )
        return Image(path=images[index])

    @server.tool()
    def page_text(run: str, document: str, page: int) -> dict[str, Any]:
        """Текст страницы так, как его прочитала система: строки с номерами и канал чтения.

        Нужен, чтобы прочитать окружение цитаты. kit.json целиком не читай: в нём все страницы.

        Args:
            run: Путь папки прогона или kit_id.
            document: Имя файла (например invoice.pdf) или doc_id.
            page: Номер страницы с 1.
        """
        return _call(ws.page_text, run, document, page)

    @server.tool()
    def list_checks(rules: str | None = None) -> dict[str, Any]:
        """Проверки системы: что сверяет каждая, режим, список и критичность из настроек.

        Args:
            rules: Файл настроек; без него rules/rules.yaml.
        """
        return _call(ws.list_checks, rules)

    @server.tool()
    def make_rules(
        name: str, changes: dict[str, dict[str, str]], base: str | None = None
    ) -> dict[str, Any]:
        """Пишет копию настроек с правками в out/rules/<name>.yaml; rules/rules.yaml не меняется.

        Поля правки: mode (off, silent, on), bucket (findings, manual),
        severity (high, medium, low). Копию передай в start_audit параметром rules.

        Args:
            name: Имя копии без расширения.
            changes: Правки по проверке, например {"G01_image_dates": {"bucket": "findings"}}.
            base: Исходный файл; без него rules/rules.yaml.
        """
        return _call(ws.make_rules, name, changes, base)

    _add_guide(server)
    return server


def _call[T](func: Callable[..., T], *args: Any) -> T:
    """Вызывает функцию инструмента и переводит ошибки запроса в текст для агента.

    Args:
        func: Функция `Workspace`.
        *args: Её аргументы.

    Returns:
        Результат функции.

    Raises:
        ToolError: Запрос нельзя выполнить или файл прогона не читается;
            текст ошибки доходит до агента.
    """
    try:
        return func(*args)
    except (ToolInputError, OSError, ValueError) as error:
        raise ToolError(str(error)) from error


def _add_guide(server: MCPServer) -> None:
    """Регистрирует файлы `agent/` как ресурсы `auditor://guide/<путь>`.

    Args:
        server: Сервер.
    """
    if not GUIDE_DIR.is_dir():
        return
    for path in sorted(GUIDE_DIR.rglob("*.md")):
        relative = path.relative_to(GUIDE_DIR).as_posix()
        server.resource(
            GUIDE_URI + relative,
            name=relative,
            description=f"Инструкция агента-оператора agent/{relative}",
            mime_type="text/markdown",
        )(_reader(path))


def _reader(path: Path) -> Callable[[], str]:
    """Создаёт функцию чтения одного файла инструкции.

    Args:
        path: Файл инструкции.

    Returns:
        Функция без аргументов, которая читает файл при каждом запросе ресурса.
    """

    def read() -> str:
        """Читает файл инструкции."""
        return path.read_text(encoding="utf-8")

    return read


def main() -> None:
    """Запускает сервер на stdio; при выходе останавливает прогоны сеанса.

    Клиент MCP завершает сервер закрытием stdin или сигналом SIGTERM. Сигнал
    переводится в обычный выход, чтобы прогон в отдельном процессе не остался без хозяина.
    """
    signal.signal(signal.SIGTERM, _exit_on_signal)
    workspace = Workspace(ROOT, ROOT / "out")
    try:
        build_server(workspace).run()
    finally:
        workspace.shutdown()


def _exit_on_signal(signum: int, _frame: object) -> None:
    """Завершает сервер штатно по сигналу, чтобы сработала остановка прогонов.

    Args:
        signum: Номер сигнала.
        _frame: Кадр стека в момент сигнала, не используется.

    Raises:
        SystemExit: Всегда, с кодом 128 плюс номер сигнала.
    """
    raise SystemExit(128 + signum)
