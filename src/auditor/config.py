"""Настройки: правила проверок из `rules/rules.yaml`, реестр норм и переменные `.env`.

Типы `RuleConfig`, `CommonConfig`, `Rules` и `Norm` повторяют раздел 5
`docs/architecture.md`, подраздел «Проверка». Поле `CommonConfig.channel_factor`
добавлено задачей 1.2: в нём лежат коэффициенты каналов для общей функции
уверенности, а правила проекта требуют держать такие числа в настройках.

Реестр норм всегда читается из папки `rules/` репозитория, какой бы файл
настроек ни был подставлен ключом `--rules`.
"""

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, field_validator

ROOT = Path(__file__).resolve().parents[2]
"""Корень репозитория: `src/auditor/config.py` лежит на два уровня ниже."""

RULES_DIR = ROOT / "rules"
"""Папка с `rules.yaml`, `norms_old.yaml` и `norms_new.yaml`."""

RuleParams = dict[str, Any]
"""Параметры одной проверки; проверка читает их по ключу."""


class RuleConfig(BaseModel):
    """Настройки одной проверки; проверка, которой нет в `rules.yaml`, получает эти значения.

    `mode` в YAML пишется в кавычках: без них YAML 1.1 читает `on` как `true`.
    Логическое значение всё равно понимается: `true` как `"on"`, `false` как `"off"`.
    """

    mode: Literal["off", "silent", "on"] = "silent"
    severity: Literal["high", "medium", "low"] = "medium"
    bucket: Literal["findings", "manual"] = "manual"
    recommendation: str = ""
    params: RuleParams = {}

    @field_validator("mode", mode="before")
    @classmethod
    def _mode_from_bool(cls, value: Any) -> Any:
        """Переводит логическое значение режима из YAML без кавычек в строку.

        Args:
            value: Значение поля из файла.

        Returns:
            `"on"` для `true`, `"off"` для `false`, иначе значение как есть.
        """
        if isinstance(value, bool):
            return "on" if value else "off"
        return value


class CommonConfig(BaseModel):
    """Общие настройки; значения по умолчанию стартовые, их подбирает калибровка.

    `confidence_threshold`: ниже порога запись уходит в список «Проверить вручную».
    `channel_factor`: коэффициент уверенности по каналу основания, текстовый слой
    выше OCR. `min_found`: порог оценки, раздел 8 архитектуры.
    `ocr_image_area_share`: доля площади страницы под самым большим изображением,
    с которой страница идёт в OCR целиком; сумма долей не считается.
    """

    grounding_threshold_text: int = 90
    grounding_threshold_ocr: int = 80
    ocr_image_area_share: float = 0.5
    confidence_threshold: float = 0.5
    group_order: list[str] = ["act", "upd", "invoice", "content_report", "fin_report"]
    min_found: int = 1
    channel_factor: dict[str, float] = {"text": 1.0, "ocr": 0.9, "vlm": 0.8}


class Rules(BaseModel):
    """Настройки прогона: блок `common` и блок `checks` по идентификатору проверки."""

    common: CommonConfig
    checks: dict[str, RuleConfig]


class Norm(BaseModel):
    """Запись реестра норм в rules/norms_old.yaml и rules/norms_new.yaml.

    `absent` означает, что в этой редакции такой нормы нет.
    """

    key: str
    source: Literal["regulation", "contract", "recommendations"]
    ref: str | None = None
    quote: str | None = None
    absent: bool = False


Norms = dict[str, dict[str, Norm]]
"""Реестр норм: редакция (`old`, `new`) → ключ нормы → норма."""


class Settings(BaseModel):
    """Переменные окружения из раздела 5 архитектуры, подраздел «Настройки».

    `llm_provider` хранит закрепление провайдера OpenRouter, разобранное из JSON;
    `None`, если переменная пуста. `llm_cache` ложно при `LLM_CACHE=off`.
    """

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_provider: dict[str, Any] | None = None
    llm_concurrency: int = 4
    llm_cache: bool = True
    cache_dir: Path = Path(".cache")
    ocr_device: Literal["cpu", "gpu"] = "cpu"


def load_rules(path: Path | None = None) -> Rules:
    """Читает настройки проверок.

    Args:
        path: Файл настроек; `None` означает `rules/rules.yaml` репозитория.

    Returns:
        Настройки прогона.

    Raises:
        FileNotFoundError: Файла нет.
        pydantic.ValidationError: Файл не проходит схему `Rules`.
    """
    path = RULES_DIR / "rules.yaml" if path is None else path
    if not path.is_file():
        raise FileNotFoundError(f"Файл настроек {path} не найден.")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.setdefault("checks", {})
    data["checks"] = data["checks"] or {}
    return Rules.model_validate(data)


def load_norms(folder: Path = RULES_DIR) -> Norms:
    """Читает реестр норм обеих редакций регламента.

    Файл редакции содержит список записей `Norm`. Файла нет, пока реестр
    не готов (задача 2.2): тогда редакция пуста.

    Args:
        folder: Папка с `norms_old.yaml` и `norms_new.yaml`.

    Returns:
        Нормы по редакции и ключу.

    Raises:
        ValueError: Ключ нормы повторяется в одном файле.
    """
    norms: Norms = {}
    for edition in ("old", "new"):
        path = folder / f"norms_{edition}.yaml"
        records = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
        table: dict[str, Norm] = {}
        for record in records or []:
            norm = Norm.model_validate(record)
            if norm.key in table:
                raise ValueError(f"{path}: ключ нормы {norm.key} повторяется.")
            table[norm.key] = norm
        norms[edition] = table
    return norms


def load_settings(env_file: Path | None = Path(".env")) -> Settings:
    """Читает переменные окружения поверх файла `.env`.

    Файл понимает строки `КЛЮЧ=значение` и комментарии с `#`. Переменная
    окружения важнее строки файла. Пустое значение считается незаданным.

    Args:
        env_file: Файл с переменными; `None` или отсутствующий файл пропускаются.

    Returns:
        Настройки; незаданные переменные получают значения по умолчанию.
    """
    values = _read_env_file(env_file) if env_file is not None else {}
    for key in _ENV_KEYS:
        if key in os.environ:
            values[key] = os.environ[key]
    fields: dict[str, Any] = {
        key.lower(): value for key, value in values.items() if key in _ENV_KEYS and value
    }
    if "llm_provider" in fields:
        fields["llm_provider"] = json.loads(fields["llm_provider"])
    if "llm_cache" in fields:
        fields["llm_cache"] = fields["llm_cache"].strip().lower() != "off"
    return Settings.model_validate(fields)


_ENV_KEYS = (
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_PROVIDER",
    "LLM_CONCURRENCY",
    "LLM_CACHE",
    "CACHE_DIR",
    "OCR_DEVICE",
)
"""Переменные из раздела 5 архитектуры."""


def _read_env_file(path: Path) -> dict[str, str]:
    """Разбирает файл `.env` без внешних пакетов.

    Args:
        path: Путь к файлу.

    Returns:
        Значения по ключу; пустой словарь, если файла нет.
    """
    if not path.is_file():
        return {}
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values
