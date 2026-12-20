from pathlib import Path

import pytest

from auditor.config import CommonConfig, RuleConfig, load_norms, load_rules, load_settings

RULES_ON = Path(__file__).parents[1] / "fixtures" / "rules_on.yaml"


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# --- rules.yaml ---


def test_quoted_mode_on_read_as_string(tmp_path):
    """Режим on в кавычках читается строкой."""
    rules = load_rules(write(tmp_path / "r.yaml", 'common: {}\nchecks:\n  T01: {mode: "on"}\n'))

    assert rules.checks["T01"].mode == "on"


@pytest.mark.parametrize(("raw", "mode"), [("on", "on"), ("off", "off"), ("yes", "on")])
def test_unquoted_mode_does_not_become_boolean(tmp_path, raw, mode):
    # YAML 1.1 читает on, off и yes как true и false.
    """Режим без кавычек не превращается в логическое значение."""
    rules = load_rules(
        write(tmp_path / "r.yaml", f"common: {{}}\nchecks:\n  T01: {{mode: {raw}}}\n")
    )

    assert rules.checks["T01"].mode == mode


def test_default_check_values():
    """Проверяет значения проверки по умолчанию."""
    config = RuleConfig()

    assert (config.mode, config.severity, config.bucket) == ("silent", "medium", "manual")


def test_without_path_repository_rules_yaml_is_read():
    """Без пути читается rules.yaml репозитория."""
    rules = load_rules(None)

    assert rules.common.confidence_threshold == CommonConfig().confidence_threshold
    # Значение, которое отличается от RuleConfig по умолчанию: файл действительно прочитан.
    assert rules.checks["E01_invoice_payments"].severity == "high"


def test_b01_enabled_in_rules_on():
    """В rules_on проверка B01 включена."""
    assert load_rules(RULES_ON).checks["B01_totals"].mode == "on"


def test_missing_settings_file_gives_clear_error(tmp_path):
    """Отсутствие файла настроек даёт понятную ошибку."""
    with pytest.raises(FileNotFoundError, match="missing.yaml"):
        load_rules(tmp_path / "missing.yaml")


# --- Реестр норм ---


def test_norms_read_by_edition(tmp_path):
    """Нормы читаются по редакциям."""
    write(
        tmp_path / "norms_old.yaml", "- {key: n1, source: regulation, ref: п. 5.9, quote: Старая}\n"
    )
    write(
        tmp_path / "norms_new.yaml",
        "- {key: n1, source: regulation, ref: п. 6.2, quote: Новая}\n"
        "- {key: n2, source: regulation, absent: true}\n",
    )

    norms = load_norms(tmp_path)

    assert norms["old"]["n1"].ref == "п. 5.9"
    assert norms["new"]["n1"].ref == "п. 6.2"
    assert norms["new"]["n2"].absent


def test_without_norm_files_registry_is_empty(tmp_path):
    """Без файлов норм реестр пуст."""
    assert load_norms(tmp_path) == {"old": {}, "new": {}}


def test_duplicate_norm_key_gives_error(tmp_path):
    """Повтор ключа нормы даёт ошибку."""
    write(
        tmp_path / "norms_new.yaml",
        "- {key: n1, source: contract}\n- {key: n1, source: contract}\n",
    )

    with pytest.raises(ValueError, match="n1"):
        load_norms(tmp_path)


# --- .env ---

ENV_KEYS = (
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_PROVIDER",
    "LLM_CONCURRENCY",
    "LLM_CACHE",
    "CACHE_DIR",
    "OCR_DEVICE",
)


@pytest.fixture
def clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_settings_read_from_env_file(tmp_path, clean_env):
    """Настройки читаются из env-файла."""
    env = write(
        tmp_path / ".env",
        "# комментарий\n"
        "LLM_BASE_URL=http://llm:8000/v1\n"
        "LLM_MODEL=test-model\n"
        'LLM_PROVIDER={"only": ["p/fp8"], "allow_fallbacks": false}\n'
        "LLM_CONCURRENCY=2\n"
        "LLM_CACHE=off\n"
        "CACHE_DIR=/tmp/cache\n"
        "OCR_DEVICE=gpu\n",
    )

    settings = load_settings(env)

    assert settings.llm_base_url == "http://llm:8000/v1"
    assert settings.llm_model == "test-model"
    assert settings.llm_provider == {"only": ["p/fp8"], "allow_fallbacks": False}
    assert settings.llm_concurrency == 2
    assert settings.llm_cache is False
    assert settings.cache_dir == Path("/tmp/cache")
    assert settings.ocr_device == "gpu"


def test_environment_variable_overrides_env_file(tmp_path, clean_env):
    """Переменная окружения важнее env-файла."""
    env = write(tmp_path / ".env", "LLM_MODEL=from-file\n")
    clean_env.setenv("LLM_MODEL", "from-env")

    assert load_settings(env).llm_model == "from-env"


def test_without_env_file_defaults_are_used(tmp_path, clean_env):
    """Без env-файла берутся значения по умолчанию."""
    settings = load_settings(tmp_path / "missing.env")

    assert settings.llm_concurrency == 4
    assert settings.llm_cache is True
    assert settings.llm_provider is None
    assert settings.ocr_device == "cpu"


def test_empty_provider_pin_means_none(tmp_path, clean_env):
    """Пустое закрепление провайдера означает None."""
    assert load_settings(write(tmp_path / ".env", "LLM_PROVIDER=\n")).llm_provider is None
