# Образ приложения: команда audit, интерфейс и OCR с моделями внутри образа.
# Сборка и запуск описаны в README.md, раздел «Запуск в Docker».

FROM ghcr.io/astral-sh/uv:0.13.14 AS uv

FROM python:3.12-slim-bookworm

COPY --from=uv /uv /uvx /usr/local/bin/

# Зависимости ставятся строго по uv.lock, без dev-группы; кеш uv лежит в кеше
# сборки, а не в слоях образа. Проект ставится
# в режиме разработки из /app/src: config.py находит rules/ от корня /app.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    CACHE_DIR=/app/cache \
    HF_HUB_OFFLINE=1 \
    DO_NOT_TRACK=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    PADDLE_PDX_CACHE_HOME=/opt/paddlex \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True

# OpenCV и Paddle из колёс PyPI ждут эти библиотеки в системе; в slim-образе их нет.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

# Модели OCR скачиваются при сборке, в работе образ в сеть за ними не ходит.
# Слой стоит до копирования src/, чтобы правка кода не перекачивала модели;
# язык и классификатор ориентации совпадают с auditor.ingest.params (tests/test_docker.py).
# Paddle в образе собран для CPU: OCR_DEVICE=gpu в этом образе не работает.
RUN HF_HUB_OFFLINE=0 python -c "from paddleocr import PaddleOCR; PaddleOCR(lang='ru', use_doc_orientation_classify=True, use_doc_unwarping=False, use_textline_orientation=False)" \
    && chmod -R a+rX /opt/paddlex

COPY src ./src
COPY rules ./rules
COPY agent ./agent
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

RUN useradd --create-home --uid 1000 auditor \
    && mkdir -p /app/data /app/out /app/cache \
    && chown -R auditor:auditor /app/out /app/cache /opt/paddlex
USER auditor

# Интерфейс Streamlit (задача 6.2); сбор статистики выключен в auditor.ui.
EXPOSE 8501
CMD ["python", "-m", "auditor.ui", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
