"""Ручная проверка клиента модели: `uv run python -m auditor.llm`.

Отправляет один запрос со схемой к модели из `.env` и печатает ответ.
Нужен ключ OpenRouter в `LLM_API_KEY` или локальный сервер. Чтобы запрос
точно ушёл к серверу, а не взялся из кеша, запускают с `LLM_CACHE=off`.
"""

import asyncio
import sys

from pydantic import BaseModel

from auditor.llm.client import LLMError, ask

SYSTEM = "Ты извлекаешь данные из документов. Отвечай только JSON."
USER = (
    "В счёте написано: «Всего к оплате: 3 000,00 руб.». "
    "Назови итог в рублях целым числом и валюту кодом ISO 4217."
)


class Probe(BaseModel):
    """Ответ пробного запроса: итог и код валюты."""

    total: int
    currency: str


def main() -> int:
    """Отправляет пробный запрос и печатает ответ.

    Returns:
        0, если модель ответила по схеме, иначе 1 с текстом ошибки в stderr.
    """
    try:
        answer = asyncio.run(ask(Probe, SYSTEM, USER, tag="llm.probe"))
    except LLMError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    print(answer.model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
