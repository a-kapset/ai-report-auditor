# Файлы прогона

Назад: [START.md](../START.md). Команда: [audit.md](audit.md).

Прогон пишет результат в `<out>/<kit_id>/`. `kit_id` состоит из первых 8 знаков хеша документов комплекта: тот же комплект даёт ту же папку.

| Файл | Что внутри | Как читать агенту |
|---|---|---|
| `report.html` | отчёт для человека: два списка, изображения страниц с рамкой | не читай, дай пользователю путь |
| `findings.json` | все записи прогона, источник для отчёта и CSV | для обзора хватает `findings.csv`; отсюда бери записи по `id` |
| `findings.csv` | по строке на запись двух списков, с файлом и страницей | удобен для краткого обзора |
| `kit.json` | извлечённый комплект вместе с разобранными страницами | целиком не читай, только точечно |
| `extracted.html` | что извлечено из каждого документа | для человека |
| `pages/` | PNG страниц с рамкой вокруг основания записи | открывай по одной |
| `run.jsonl` | журнал: стадии, вызовы модели, время | при разборе сбоев |

## findings.json

| Поле | Значение |
|---|---|
| `kit_id`, `created_at`, `model` | комплект, время прогона в UTC, модель |
| `findings` | записи обоих списков отчёта, список задан полем `bucket` |
| `silent` | записи проверок в режиме silent; в отчёт и CSV не идут |
| `skipped` | пропущенные проверки: `check_id` и `reason` |
| `timings` | секунды по стадиям |

Поля записи:

| Поле | Значение |
|---|---|
| `id` | отпечаток: проверка, места основания, значения; одинаков в разных прогонах |
| `check_id`, `type` | проверка (`B01_totals`) и тип замечания (A…J) |
| `message` | текст в манере проверяющего |
| `recommendation` | что проверить вручную |
| `severity` | `high`, `medium`, `low` |
| `bucket` | `findings` («Замечания») или `manual` («Проверить вручную») |
| `confidence` | уверенность от 0 до 1 |
| `compared` | стороны сравнения: `label`, `value`, `evidence`, `entity_id` |
| `norm` | норма: `source`, `ref`, `quote`, `edition` |

`evidence` стороны указывает документ (`doc_id`), страницу (`page`, с 1), цитату (`quote`), рамку (`bbox`, пункты PDF) и канал чтения (`channel`: `text`, `ocr`, `vlm`). Имя файла по `doc_id` даёт `kit.json` (`documents[].path`), столбец `file` в `findings.csv` или инструмент `get_finding`.

## findings.csv

Кодировка UTF-8 с BOM, разделитель «;». Столбцы: `id`, `bucket`, `severity`, `type`, `check_id`, `file`, `page`, `message`, `compared`, `norm_source`, `norm_ref`, `norm_edition`, `confidence`, `recommendation`.

## Текст страницы

Инструмент `page_text` или скрипт, который читает `kit.json` в Python и печатает только строки одной страницы:

```
uv run python - out/<kit_id> invoice.pdf 1 <<'EOF'
import json, sys
from pathlib import Path
run, name, number = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
kit = json.loads((run / "kit.json").read_text(encoding="utf-8"))
doc = next(d for d in kit["documents"] if Path(d["path"]).name == name)
page = next(p for p in doc["pages"] if p["number"] == number)
for line in page["lines"]:
    print(line["id"], line["channel"], line["text"])
EOF
```

Текст на изображениях страницы лежит в `page["images"][i]["lines"]`.
