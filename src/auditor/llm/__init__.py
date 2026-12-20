"""Клиент модели: схема ответа, повторы, кеш на диске, журнал вызовов.

Стадии собирают список `Request` и вызывают `ask_all`; асинхронный код
вызывает `ask`. Оба идут через общий клиент, который читает настройки
из `.env` (`config.load_settings`). Тесты подставляют свой клиент
через `set_client`.
"""

from auditor.llm.client import (
    LLMClient,
    LLMError,
    Request,
    ask,
    ask_all,
    cache_key,
    journal_path,
    set_client,
)

__all__ = [
    "LLMClient",
    "LLMError",
    "Request",
    "ask",
    "ask_all",
    "cache_key",
    "journal_path",
    "set_client",
]
