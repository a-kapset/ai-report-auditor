from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]


def test_app_has_readiness_check():
    """Приложение проверяет готовность."""
    healthcheck = SERVICES["app"]["healthcheck"]

    assert healthcheck["test"][0] == "CMD"
    assert "8501/_stcore/health" in " ".join(healthcheck["test"])


def test_app_runs_ui_without_telemetry():
    """Приложение запускает интерфейс без телеметрии."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    command = [line for line in dockerfile.splitlines() if line.startswith("CMD")]

    assert command and "auditor.ui" in command[-1]
    assert "STREAMLIT_BROWSER_GATHER_USAGE_STATS=false" in dockerfile


def test_app_does_not_depend_on_local_model():
    # Профиль по умолчанию работает через OpenRouter: локальная модель в своём профиле.
    """Приложение не зависит от локальной модели."""
    assert "profiles" not in SERVICES["app"]
    assert "depends_on" not in SERVICES["app"]
    assert SERVICES["llm"]["profiles"] == ["local-llm"]


def test_app_port_open_only_on_this_machine():
    """Порт приложения открыт только на этой машине."""
    assert all(port.startswith("127.0.0.1:") for port in SERVICES["app"]["ports"])


def test_model_image_version_pinned():
    """Версия образа модели закреплена."""
    image = SERVICES["llm"]["image"]

    name, _, tag = image.partition(":")
    assert name == "vllm/vllm-openai"
    assert tag.startswith("v") and tag[1:].replace(".", "").isdigit()


def test_model_server_works_without_network_and_telemetry():
    """Сервер модели работает без сети и телеметрии."""
    environment = SERVICES["llm"]["environment"]

    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["VLLM_NO_USAGE_STATS"] == "1"
    assert environment["DO_NOT_TRACK"] == "1"


def test_model_weights_mounted_read_only_volume():
    """Веса модели подключены томом только для чтения."""
    assert any(volume.endswith(":/models:ro") for volume in SERVICES["llm"]["volumes"])


def test_card_number_and_memory_fraction_come_from_settings():
    """Номер карты и доля памяти берутся из настроек."""
    command = " ".join(SERVICES["llm"]["command"])
    devices = SERVICES["llm"]["deploy"]["resources"]["reservations"]["devices"][0]

    assert "${VLLM_GPU_MEMORY" in command
    assert devices["device_ids"] == ["${VLLM_GPU:-0}"]


def test_customer_documents_and_keys_not_in_image():
    """В образ не попадают документы заказчика и ключи."""
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()

    for path in ("data/original", ".env", ".cache", "out", ".git"):
        assert path in ignored


def _dockerfile() -> str:
    return (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_ocr_models_in_image_and_do_not_check_network():
    """Модели OCR лежат в образе и не проверяют сеть."""
    dockerfile = _dockerfile()

    assert "PADDLE_PDX_CACHE_HOME=/opt/paddlex" in dockerfile
    assert "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True" in dockerfile


def test_ocr_models_at_build_same_as_in_parse():
    # Слой с моделями стоит до копирования src/, поэтому язык и классификатор
    # ориентации записаны в Dockerfile отдельно и должны совпадать с params.
    """Модели OCR при сборке те же, что в разборе."""
    from auditor.ingest import params

    download = next(line for line in _dockerfile().splitlines() if "PaddleOCR(" in line)

    assert f"lang='{params.OCR_LANG}'" in download
    assert "use_doc_orientation_classify=True" in download
    assert params.OCR_ORIENTATION


def test_image_has_ocr_system_libraries():
    """В образе есть системные библиотеки OCR."""
    dockerfile = _dockerfile()

    for package in ("libgl1", "libglib2.0-0", "libgomp1"):
        assert package in dockerfile
