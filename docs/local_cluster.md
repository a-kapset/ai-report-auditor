# Модель на сервере в локальной сети

В этом варианте приложение работает на машине проверяющего, а модель работает на сервере с видеокартами в локальной сети компании. Сервер модели запускается в llama.cpp с весами GGUF и проектором изображений. Документы комплекта не выходят за пределы сети компании. Код приложения тот же: вариант включается профилем настроек, файл `.env` не меняется.

Вариант проверен 19 декабря 2026 года. На тестовом сервере команды работали llama.cpp сборки b13043 и модель Qwen4-35B-A3B в квантовании Q4_K_M на двух видеокартах. Приложение работало на Linux и связывалось с сервером через VPN.

## Сервер модели

### Файлы

Серверу нужны два файла: веса модели и проектор изображений. Оба файла берут из одного репозитория [lmstudio-community/Qwen4-35B-A3B-GGUF](https://huggingface.co/lmstudio-community/Qwen4-35B-A3B-GGUF).

| Файл | Размер | sha256 |
|---|---|---|
| `Qwen4-35B-A3B-Q4_K_M.gguf` | 36,1 ГБ | `f471cd0986419792f35f7f8459f710490375c91eec7960a3a72bbde8fd50b88b` |
| `mmproj-Qwen4-35B-A3B-BF16.gguf` | 0,9 ГБ | `af28c20c2a8a0f2f1779f0bef109178724cac9c6c257e17d2e178c217c55e26a` |

Без проектора сервер отвечает на изображение ошибкой 500 «image input is not supported». Изображения система отправляет модели, когда читает фотографии и штампы содержательного отчёта. Поэтому без проектора команда `audit` завершается с кодом 1 на первом же комплекте с фотографиями.

Файлы скачивают в папку с весами на сервере, ниже это `/models`:

```
cd /models
wget -c -O Qwen4-35B-A3B-Q4_K_M.gguf \
  https://huggingface.co/lmstudio-community/Qwen4-35B-A3B-GGUF/resolve/main/Qwen4-35B-A3B-Q4_K_M.gguf
wget -c -O mmproj-Qwen4-35B-A3B-BF16.gguf \
  https://huggingface.co/lmstudio-community/Qwen4-35B-A3B-GGUF/resolve/main/mmproj-Qwen4-35B-A3B-BF16.gguf
sha256sum -c <<'EOF'
f471cd0986419792f35f7f8459f710490375c91eec7960a3a72bbde8fd50b88b  Qwen4-35B-A3B-Q4_K_M.gguf
af28c20c2a8a0f2f1779f0bef109178724cac9c6c257e17d2e178c217c55e26a  mmproj-Qwen4-35B-A3B-BF16.gguf
EOF
```

Если у сервера нет выхода в интернет, файлы скачивают на другой машине и копируют на сервер через `scp`. Проектор в BF16 рассчитан на видеокарты поколения Ampere и новее. Для более старых карт берут проектор F16 из [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF): файл `mmproj-F16.gguf`, sha256 `3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6`.

### Запуск

Нужен llama.cpp, собранный с CUDA, в версии с поддержкой Qwen4. Сервер команды запускался так:

```
CUDA_VISIBLE_DEVICES=0,1 ~/llama.cpp/build/bin/llama-server \
  --model /models/Qwen4-35B-A3B-Q4_K_M.gguf \
  --mmproj /models/mmproj-Qwen4-35B-A3B-BF16.gguf \
  --ctx-size 512000 \
  --parallel 2 \
  --n-gpu-layers 100 \
  --flash-attn on \
  --host 0.0.0.0 \
  --port 8080 \
  --jinja \
  --reasoning-format none \
  --reasoning-budget 128 \
  --n-predict 65000 \
  --cache-ram 64000 \
  --metrics
```

Для системы важны пять флагов:

| Флаг | Что он даёт системе |
|---|---|
| `--mmproj` | модель читает изображения |
| `--parallel` | столько запросов сервер обрабатывает одновременно; `LLM_CONCURRENCY` в профиле ставят не больше этого числа |
| `--ctx-size` | общий контекст, он делится между слотами поровну |
| `--jinja` | сервер применяет шаблон чата модели; через шаблон клиент системы выключает рассуждение модели (`enable_thinking: false`) |
| `--host 0.0.0.0` | сервер принимает запросы из локальной сети |

Клиент системы просит у модели до 16 000 токенов ответа, к ним добавляется запрос с текстом страниц. На сервере команды на один слот приходится 256 000 токенов контекста.

Сервер проверяют с машины проверяющего:

```
curl -s http://10.0.0.5:8080/props | python3 -c "import json,sys; p=json.load(sys.stdin); print(p['modalities'], p['total_slots'])"
```

В ответе должно быть `'vision': True`, а число слотов должно совпадать с `--parallel`.

## Профиль настроек приложения

Профиль создают из образца:

```
cp .env.local-cluster.example .env.local-cluster
```

В `.env.local-cluster` вписывают адрес сервера в `LLM_BASE_URL` и имя модели в `LLM_MODEL`. Файл `.env.local-cluster` в git не попадает. Имя модели сервер отдаёт в `/v1/models`, у llama.cpp это путь к файлу GGUF на сервере:

```
curl -s http://10.0.0.5:8080/v1/models | python3 -c "import json,sys; print(json.load(sys.stdin)['data'][0]['id'])"
```

Профиль включают в текущей оболочке bash или zsh, на Windows в Git Bash или WSL:

```
set -a; . ./.env.local-cluster; set +a
```

Переменная окружения важнее строки файла `.env` (функция `auditor.config.load_settings`), поэтому `.env` не меняется. Пустые `LLM_PROVIDER` и `LLM_API_KEY` из профиля тоже перекрывают значения `.env`. В новой оболочке без профиля система снова берёт настройки из `.env`.

Связь с моделью проверяет пробный запрос:

```
uv run python -m auditor.llm
```

Модель должна ответить `{"total":3000,"currency":"RUB"}`.

## Запуск проверки

### Через uv

```
set -a; . ./.env.local-cluster; set +a
uv run audit data/synthetic/mini_clean --out out/
uv run python -m eval.run data/synthetic/ --out out/eval_local
```

### Через Docker

Если сервер модели доступен только через VPN, контейнер в сети `docker compose` до него не доходит. На машине команды запрос из такого контейнера завершался по таймауту. Контейнер с сетью хоста (`--network host`) до сервера доходит. Настройки он берёт из того же профиля:

```
docker compose build app
docker run --rm --network host --env-file .env.local-cluster \
  -v "$PWD/data:/app/data:ro" -v "$PWD/out:/app/out" -v ai-auditor_cache:/app/cache \
  ai-auditor-app:local audit data/synthetic/mini_clean --out out/
```

Интерфейс в контейнере с сетью хоста запускают на адресе `127.0.0.1`:

```
docker run -d --name auditor-ui --network host --env-file .env.local-cluster \
  -v "$PWD/data:/app/data:ro" -v "$PWD/out:/app/out" -v ai-auditor_cache:/app/cache \
  ai-auditor-app:local \
  python -m auditor.ui --server.address=127.0.0.1 --server.port=8501 --server.headless=true
```

С сетью хоста контейнер открывает порт прямо на машине. Команда образа по умолчанию слушает адрес `0.0.0.0`, и тогда интерфейс с документами был бы виден всей локальной сети. Адрес `127.0.0.1` оставляет интерфейс доступным только с этой машины, как в `docker-compose.yml`. Интерфейс открывается по адресу `http://127.0.0.1:8501`, контейнер останавливают командой `docker rm -f auditor-ui`.

## Результаты

Итоги проверки 19 декабря 2026 года собраны в [отчёте о запуске в локальной сети](reports/9.2_local_cluster.md). На восьми сгенерированных комплектах найдено 5 из 8 внесённых ошибок, как с моделью Qwen3.6-35B-A3B через OpenRouter. Восемь комплектов, 70 страниц, проходят за 707 с без кеша и за 5,5 с с кешем ответов. Модель с проектором занимает 36,6 ГиБ видеопамяти на двух RTX A5000.

## Типичные сбои

| Что видно | Причина | Что делать |
|---|---|---|
| `audit: ошибка: Сервер модели вернул ошибку 500: ... image input is not supported` | сервер запущен без проектора | перезапустить сервер с `--mmproj` |
| `Сервер модели http://…/v1 недоступен: Request timed out` при запуске в Docker | контейнер в сети compose не проходит через VPN | запускать контейнер с `--network host` или запускать проверку через uv |
| `сервер модели не ответил за 300 с` | запросы ждут в очереди сервера, если `LLM_CONCURRENCY` больше числа слотов | поставить в профиле `LLM_CONCURRENCY` не больше `--parallel` |
| в ответе `{"total":3000,...}` нет, а настройки указывают на OpenRouter | профиль не включён в этой оболочке | выполнить `set -a; . ./.env.local-cluster; set +a` в той же оболочке |
