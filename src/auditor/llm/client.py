"""Клиент модели: схема ответа, повторы, кеш на диске, журнал вызовов.

Один клиент на все стадии (раздел 5 архитектуры, «Сигнатуры стадий»).
`ask` передаёт JSON-схему из Pydantic текстом в системной инструкции
(`SCHEMA_MODE`), проверяет ответ схемой и при ошибке повторяет запрос
с текстом ошибки, всего до трёх попыток. Сетевые сбои и ответы 429 и 5xx
повторяет сам SDK openai.

Ответ ограничен `MAX_TOKENS`. В каждом режиме у модели своя петля: на строгой
схеме (`response_format`) она пишет пробелы до конца лимита, в текстовом
режиме повторяет элементы списка. Обрезанный ответ клиент сразу запрашивает
ещё раз в другом режиме. Сервер без поддержки `response_format` получает схему
только текстом. Каждый запрос ограничен `REQUEST_TIMEOUT`: сервер, который
держит соединение открытым, не останавливает прогон.

Ответ кешируется на диске по хешу запроса: модель, закрепление провайдера,
промпт, схема и изображения. При `LLM_CACHE=off` ответы из кеша не читаются,
но записываются. Каждый вызов пишется строкой в журнал JSONL.
Рассуждение модели выключено: на OpenRouter полем `reasoning`, на vLLM
шаблоном чата Qwen (`enable_thinking`).
"""

import asyncio
import base64
import hashlib
import json
import mimetypes
import time
import weakref
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import httpx2
import openai
from pydantic import BaseModel, ValidationError

from auditor.config import Settings, load_settings

ATTEMPTS = 3
"""Сколько раз модель получает запрос, пока ответ не пройдёт схему."""

MAX_TOKENS = 16000
"""Потолок длины ответа. Самый длинный ответ на шести пакетах занял 7273 токена
(таблица), 95 % ответов короче 2030. Петля пробелов обрывается примерно за минуту."""

REQUEST_TIMEOUT = 300.0
"""Сколько секунд ждать один ответ сервера. Таймаут чтения SDK не срабатывает,
когда сервер присылает пробелы или держит соединение открытым."""

FEEDBACK_CHARS = 4000
"""Сколько символов неверного ответа возвращать модели в повторе с текстом ошибки."""

SCHEMA_MODE: Literal["text", "response_format"] = "text"
"""Как передавать схему в первом запросе. Текстом в инструкции: на шести пакетах
14 декабря строгая схема давала пустые ответы (3 из 15 шапок) и пустые строки ФО
(0 % полей против 66 % в текстовом режиме на четырёх пакетах)."""


class LLMError(Exception):
    """Модель не дала ответа по схеме или сервер модели вернул ошибку."""


@dataclass(frozen=True)
class _Reply:
    """Один ответ сервера: текст, расход токенов, причина остановки и режим схемы."""

    content: str
    usage: dict[str, int]
    finish_reason: str | None
    mode: str

    @property
    def truncated(self) -> bool:
        """Ответ оборван по лимиту токенов."""
        return self.finish_reason == "length"


@dataclass(frozen=True)
class Request:
    """Запрос для `ask_all`; поля те же, что аргументы `ask`."""

    schema: type[BaseModel]
    system: str
    user: str
    images: Sequence[Path] = ()
    tag: str = ""


def cache_key(
    *,
    model: str,
    provider: dict[str, Any] | None,
    system: str,
    user: str,
    schema: type[BaseModel],
    images: Sequence[bytes],
    schema_mode: str = SCHEMA_MODE,
) -> str:
    """Строит ключ кеша ответа.

    Args:
        model: Имя модели.
        provider: Закрепление провайдера или `None`.
        system: Системная инструкция.
        user: Текст запроса.
        schema: Схема ответа.
        images: Байты изображений в порядке передачи.
        schema_mode: Как передаётся схема в первом запросе; ответы разных режимов
            различаются, поэтому режим входит в ключ.

    Returns:
        sha256 от всех входов в каноническом JSON.
    """
    payload = {
        "model": model,
        "provider": provider,
        "system": system,
        "user": user,
        "schema": schema.model_json_schema(),
        "images": [hashlib.sha256(image).hexdigest() for image in images],
        "schema_mode": schema_mode,
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


class LLMClient:
    """Клиент модели с кешем, журналом и ограничением одновременных запросов.

    Клиент SDK и семафор создаются отдельно для каждого цикла событий:
    `ask_all` запускает свой цикл, а соединения и семафор к циклу привязаны.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        max_retries: int = 2,
        journal: Path | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._max_retries = max_retries
        self._cache_dir = settings.cache_dir / "llm"
        self._journal = journal or self._cache_dir / "calls.jsonl"
        self._schema_supported = True
        self._by_loop: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, tuple[openai.AsyncOpenAI, asyncio.Semaphore]
        ] = weakref.WeakKeyDictionary()

    @property
    def journal(self) -> Path:
        """Файл журнала вызовов JSONL, куда клиент дописывает каждый вызов."""
        return self._journal

    async def ask[T: BaseModel](
        self,
        schema: type[T],
        system: str,
        user: str,
        images: Sequence[Path] = (),
        *,
        tag: str,
    ) -> T:
        """Спрашивает модель и возвращает ответ, проверенный схемой.

        Args:
            schema: Схема ответа.
            system: Системная инструкция.
            user: Текст запроса.
            images: Изображения во входе.
            tag: Метка вызова для журнала, например `extract.act`.

        Returns:
            Ответ модели в виде объекта схемы.

        Raises:
            LLMError: Ответ не прошёл схему за `ATTEMPTS` попыток или сервер вернул ошибку.
        """
        settings = self._settings
        blobs = [Path(image).read_bytes() for image in images]
        key = cache_key(
            model=settings.llm_model,
            provider=settings.llm_provider,
            system=system,
            user=user,
            schema=schema,
            images=blobs,
            schema_mode=SCHEMA_MODE,
        )
        started = time.perf_counter()
        cached = self._read_cache(key) if settings.llm_cache else None
        if cached is not None:
            self._log(tag, key, cache_hit=True, attempts=0, started=started)
            return schema.model_validate_json(cached)

        client, semaphore = self._resources()
        conversation: list[dict[str, Any]] = [
            {"role": "user", "content": _user_content(user, images, blobs)}
        ]
        usage: dict[str, int] = {}
        error: Exception | None = None
        mode = self._mode()
        attempt = 0
        try:
            async with semaphore:
                for attempt in range(1, ATTEMPTS + 1):
                    text_mode = self._mode() == "text"
                    reply = await self._complete(
                        client, schema, system, conversation, tag=tag, text_mode=text_mode
                    )
                    _add_usage(usage, reply.usage)
                    mode = reply.mode
                    if reply.truncated and self._schema_supported:
                        # Петля модели в одном режиме: тот же запрос в другом режиме.
                        reply = await self._complete(
                            client, schema, system, conversation, tag=tag, text_mode=not text_mode
                        )
                        _add_usage(usage, reply.usage)
                        mode = f"{reply.mode}_after_length"
                    if reply.truncated:
                        # Оборванный ответ не принимается, даже если JSON случайно цел.
                        error = LLMError("ответ оборван по лимиту токенов")
                        continue
                    try:
                        result = schema.model_validate_json(_json_text(reply.content))
                    except ValidationError as failure:
                        error = failure
                        conversation += [
                            {"role": "assistant", "content": _feedback(reply.content)},
                            {
                                "role": "user",
                                "content": f"Ответ не прошёл проверку схемы: {failure}. "
                                "Верни исправленный JSON по той же схеме, без пояснений.",
                            },
                        ]
                        continue
                    self._write_cache(key, result.model_dump_json())
                    self._log(
                        tag,
                        key,
                        cache_hit=False,
                        attempts=attempt,
                        started=started,
                        usage=usage,
                        mode=mode,
                        finish_reason=reply.finish_reason,
                    )
                    return result
        except LLMError as failure:
            # Сервер не ответил или вернул ошибку: вызов всё равно попадает в журнал.
            self._log(
                tag,
                key,
                cache_hit=False,
                attempts=attempt,
                started=started,
                usage=usage,
                error=str(failure),
                mode=mode,
            )
            raise
        self._log(
            tag,
            key,
            cache_hit=False,
            attempts=ATTEMPTS,
            started=started,
            usage=usage,
            error=str(error),
            mode=mode,
        )
        raise LLMError(
            f"{tag}: ответ модели не прошёл схему {schema.__name__} за {ATTEMPTS} попытки: {error}"
        )

    def ask_all(self, requests: Sequence[Request]) -> list[Any]:
        """Выполняет запросы параллельно и возвращает ответы в порядке запросов.

        Граница между синхронным и асинхронным кодом: стадии вызывают эту
        функцию и сами цикл событий не запускают. Число одновременных запросов
        ограничено `LLM_CONCURRENCY`.

        Args:
            requests: Запросы.

        Returns:
            Ответы в том же порядке.

        Raises:
            LLMError: Хотя бы один запрос не получил ответа по схеме.
        """

        async def gather() -> list[Any]:
            return await asyncio.gather(
                *(self.ask(r.schema, r.system, r.user, r.images, tag=r.tag) for r in requests)
            )

        return asyncio.run(gather())

    async def _complete(
        self,
        client: openai.AsyncOpenAI,
        schema: type[BaseModel],
        system: str,
        conversation: list[dict[str, Any]],
        *,
        tag: str,
        text_mode: bool = False,
    ) -> _Reply:
        """Отправляет один запрос к серверу модели.

        Если сервер отвергает `response_format`, клиент запоминает это и
        отправляет схему текстом в системной инструкции, сейчас и дальше.

        Args:
            client: Клиент SDK.
            schema: Схема ответа.
            system: Системная инструкция.
            conversation: Сообщения после системной инструкции.
            tag: Метка вызова для текста ошибки.
            text_mode: Схема текстом в инструкции только для этого запроса.

        Returns:
            Текст ответа, расход токенов и причина остановки генерации.

        Raises:
            LLMError: Сервер недоступен, вернул ошибку или не ответил за `REQUEST_TIMEOUT`.
        """
        settings = self._settings
        response_format: object = openai.omit
        mode = "text"
        if self._schema_supported and not text_mode:
            mode = "response_format"
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": True,
                },
            }
            instruction = system
        else:
            instruction = _with_schema(system, schema)
        messages: Any = [{"role": "system", "content": instruction}, *conversation]
        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(
                    model=settings.llm_model,
                    messages=messages,
                    temperature=0,
                    max_tokens=MAX_TOKENS,
                    response_format=cast(Any, response_format),
                    extra_body=self._extra_body(),
                ),
                timeout=REQUEST_TIMEOUT,
            )
        except TimeoutError as error:
            raise LLMError(f"{tag}: сервер модели не ответил за {REQUEST_TIMEOUT:g} с") from error
        except openai.BadRequestError as error:
            if self._schema_supported and not text_mode and _rejects_schema(error):
                self._schema_supported = False
                return await self._complete(client, schema, system, conversation, tag=tag)
            raise LLMError(f"Сервер модели отклонил запрос: {error.message}") from error
        except openai.APIStatusError as error:
            raise LLMError(self._status_message(error)) from error
        except openai.APIConnectionError as error:
            raise LLMError(f"Сервер модели {settings.llm_base_url} недоступен: {error}") from error
        usage = response.usage
        tokens = (
            {"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens}
            if usage
            else {}
        )
        choice = response.choices[0]
        return _Reply(choice.message.content or "", tokens, choice.finish_reason, mode)

    def _mode(self) -> str:
        """Режим первого запроса: `SCHEMA_MODE`, а без поддержки схемы сервером текст."""
        return SCHEMA_MODE if self._schema_supported else "text"

    def _extra_body(self) -> dict[str, Any]:
        """Собирает поля запроса вне стандарта OpenAI.

        Returns:
            Для OpenRouter закрепление провайдера и выключенное рассуждение,
            для локального сервера без закрепления выключенное рассуждение
            через шаблон чата Qwen.
        """
        provider = self._settings.llm_provider
        if provider:
            return {"provider": provider, "reasoning": {"enabled": False}}
        return {"chat_template_kwargs": {"enable_thinking": False}}

    def _status_message(self, error: openai.APIStatusError) -> str:
        """Объясняет ошибку сервера модели словами, понятными без кода.

        Args:
            error: Ошибка SDK с кодом ответа.

        Returns:
            Текст для `LLMError`.
        """
        settings = self._settings
        if error.status_code in (401, 403):
            return f"Сервер модели не принял ключ LLM_API_KEY: {error.message}"
        if settings.llm_provider and error.status_code in (404, 502, 503):
            return (
                f"Закреплённый провайдер {json.dumps(settings.llm_provider)} недоступен: "
                f"{error.message}. Запасные провайдеры запрещены, чтобы прогоны оставались "
                "сравнимыми; другого провайдера задают в LLM_PROVIDER файла .env осознанно."
            )
        return f"Сервер модели вернул ошибку {error.status_code}: {error.message}"

    def _resources(self) -> tuple[openai.AsyncOpenAI, asyncio.Semaphore]:
        """Возвращает клиент SDK и семафор текущего цикла событий."""
        loop = asyncio.get_running_loop()
        resources = self._by_loop.get(loop)
        if resources is None:
            settings = self._settings
            http_client = httpx2.AsyncClient(transport=self._transport) if self._transport else None
            client = openai.AsyncOpenAI(
                api_key=settings.llm_api_key or "not-set",
                base_url=settings.llm_base_url or None,
                max_retries=self._max_retries,
                http_client=http_client,
            )
            resources = (client, asyncio.Semaphore(settings.llm_concurrency))
            self._by_loop[loop] = resources
        return resources

    def _read_cache(self, key: str) -> str | None:
        """Читает ответ из кеша.

        Args:
            key: Ключ кеша.

        Returns:
            JSON ответа или `None`, если записи нет.
        """
        path = self._cache_dir / f"{key}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))["response"]

    def _write_cache(self, key: str, response: str) -> None:
        """Записывает проверенный ответ в кеш через временный файл.

        Args:
            key: Ключ кеша.
            response: JSON ответа.
        """
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._cache_dir / f"{key}.json"
        record = {"key": key, "model": self._settings.llm_model, "response": response}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def _log(
        self,
        tag: str,
        key: str,
        *,
        cache_hit: bool,
        attempts: int,
        started: float,
        usage: dict[str, int] | None = None,
        error: str | None = None,
        mode: str | None = None,
        finish_reason: str | None = None,
    ) -> None:
        """Дописывает вызов в журнал JSONL.

        Args:
            tag: Метка вызова.
            key: Ключ кеша.
            cache_hit: Ответ взят из кеша.
            attempts: Сколько раз модель получила запрос.
            started: Время начала по `time.perf_counter`.
            usage: Расход токенов последнего ответа.
            error: Текст ошибки, если ответа по схеме нет.
            mode: Как передана схема; по умолчанию текущий режим клиента.
            finish_reason: Причина остановки генерации последнего ответа.
        """
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "event": "llm",
            "tag": tag,
            "model": self._settings.llm_model,
            "provider": self._settings.llm_provider,
            "key": key,
            "cache_hit": cache_hit,
            "attempts": attempts,
            "seconds": round(time.perf_counter() - started, 3),
            "schema_mode": mode or self._mode(),
            **(usage or {}),
        }
        if finish_reason:
            record["finish_reason"] = finish_reason
        if error:
            record["error"] = error
        self._journal.parent.mkdir(parents=True, exist_ok=True)
        with self._journal.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


def _add_usage(total: dict[str, int], usage: dict[str, int]) -> None:
    """Прибавляет расход токенов одного ответа к расходу вызова.

    Args:
        total: Расход вызова, меняется на месте.
        usage: Расход одного ответа сервера.
    """
    for name, value in usage.items():
        total[name] = total.get(name, 0) + value


def _feedback(content: str) -> str:
    """Укорачивает неверный ответ модели для повтора с текстом ошибки.

    Args:
        content: Ответ модели, не прошедший схему.

    Returns:
        Ответ без хвостовых пробелов, не длиннее `FEEDBACK_CHARS` символов,
        с пометкой, если он обрезан.
    """
    text = content.rstrip()
    if len(text) <= FEEDBACK_CHARS:
        return text
    return text[:FEEDBACK_CHARS] + "\n[ответ обрезан]"


def _user_content(
    user: str, images: Sequence[Path], blobs: Sequence[bytes]
) -> list[dict[str, Any]]:
    """Собирает вход пользователя: текст и изображения в виде data URL.

    Args:
        user: Текст запроса.
        images: Пути изображений; по расширению определяется тип.
        blobs: Байты тех же изображений.

    Returns:
        Части сообщения в формате chat completions.
    """
    parts: list[dict[str, Any]] = [{"type": "text", "text": user}]
    for path, blob in zip(images, blobs, strict=True):
        mime = mimetypes.guess_type(str(path))[0] or "image/png"
        url = f"data:{mime};base64,{base64.b64encode(blob).decode()}"
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _with_schema(system: str, schema: type[BaseModel]) -> str:
    """Добавляет схему ответа в инструкцию для сервера без `response_format`.

    Args:
        system: Системная инструкция.
        schema: Схема ответа.

    Returns:
        Инструкция с требованием ответить одним объектом JSON по схеме.
    """
    text = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    return f"{system}\n\nОтветь одним объектом JSON без пояснений, по схеме:\n{text}"


def _json_text(content: str) -> str:
    """Достаёт JSON из ответа модели.

    Сервер без поддержки схемы может обернуть JSON в блок кода или добавить
    текст вокруг. Берётся участок от первой «{» до последней «}».

    Args:
        content: Текст ответа.

    Returns:
        Предполагаемый JSON; если скобок нет, текст как есть.
    """
    start, end = content.find("{"), content.rfind("}")
    return content[start : end + 1] if 0 <= start < end else content


def _rejects_schema(error: openai.BadRequestError) -> bool:
    """Проверяет, что сервер отверг именно `response_format`.

    Args:
        error: Ошибка 400 от сервера.

    Returns:
        Истина, если в сообщении названы `response_format`, `json_schema`
        или структурированный вывод.
    """
    text = str(error.message).lower()
    return any(word in text for word in ("response_format", "json_schema", "structured"))


_CLIENT: LLMClient | None = None


def set_client(client: LLMClient | None) -> None:
    """Задаёт клиент для модульных `ask` и `ask_all`.

    Args:
        client: Клиент; `None` возвращает клиент по умолчанию из настроек `.env`.
    """
    global _CLIENT
    _CLIENT = client


def journal_path() -> Path:
    """Возвращает файл журнала вызовов общего клиента.

    Конвейер запоминает размер этого файла в начале прогона и переносит
    новые записи в `run.jsonl`.
    """
    return _default().journal


def _default() -> LLMClient:
    """Возвращает заданный клиент или создаёт его из `load_settings()`."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = LLMClient(load_settings())
    return _CLIENT


async def ask[T: BaseModel](
    schema: type[T],
    system: str,
    user: str,
    images: Sequence[Path] = (),
    *,
    tag: str,
) -> T:
    """Спрашивает модель через общий клиент; см. `LLMClient.ask`."""
    return await _default().ask(schema, system, user, images, tag=tag)


def ask_all(requests: Sequence[Request]) -> list[Any]:
    """Выполняет запросы через общий клиент; см. `LLMClient.ask_all`."""
    return _default().ask_all(requests)
