"""Готовит примеры отчётов из синтетических PDF с записанными ответами модели."""

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
from collections import Counter
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

import yaml

from auditor import llm, pipeline
from auditor.checks.registry import REGISTRY
from auditor.config import RuleConfig, load_rules
from auditor.ingest import ocr
from auditor.models import Report

CASES = {
    "mini_invoice_sum": Counter({"B01_totals": 1}),
    "mini_act_qty": Counter({"B01_totals": 1, "B02_rows": 2}),
    "mini_fin_month": Counter({"C01_periods": 1}),
}


def _answers(name: str) -> dict[str, Any]:
    """Готовит ответ для конкретной синтетической правки по тексту её PDF."""
    answers = yaml.safe_load(Path("tests/e2e/answers.yaml").read_text(encoding="utf-8"))
    invoices = answers.pop("invoices")
    answers["header:invoice:1"] = invoices.get(name, invoices["mini_clean"])
    if name == "mini_act_qty":
        total = {"raw": "117 500,00", "quote": "на сумму 117 500,00 руб.", "line_ids": [21]}
        answers["header:act:1"]["total"] = total
        act = answers["tables:act:1"]
        act["total"] = total
        act["rows"][1]["fact_qty"] = {"raw": "10", "quote": "10 2 500,00", "line_ids": [13]}
        act["rows"][1]["fact_amount"] = {
            "raw": "25 000,00",
            "quote": "10 2 500,00 25 000,00",
            "line_ids": [13],
        }
        table = answers["tables:fin_table:1"]
        # В графе «Кол-во факт» заголовок разбит по вертикали на три строки.
        table["qty_fact_heading"] = {
            "raw": "Кол-во факт",
            "quote": "Кол- во факт",
            "line_ids": [6, 7, 8],
        }
        fin = table["rows"][1]
        fin["qty_plan"] = {"raw": "12", "quote": "шт. 12", "line_ids": [12]}
        fin["qty_fact"] = {"raw": "12", "quote": "12 30 000,00", "line_ids": [12]}
    if name == "mini_fin_month":
        period = "с 01.09.2026 по 30.09.2026"
        answers["header:fin_report:1"]["period"] = {"raw": period, "quote": period, "line_ids": [4]}
    return answers


def _forbid_network(*args: Any, **kwargs: Any) -> None:
    """Останавливает прогон при сетевой попытке."""
    raise RuntimeError("Сеть запрещена для генерации черновиков")


def _pdfs(source: Path, dest: Path) -> dict[str, str]:
    """Копирует PDF комплекта во временную папку и считает их хеши."""
    dest.mkdir()
    hashes = {}
    for file in sorted(source.glob("*.pdf")):
        data = file.read_bytes()
        hashes[file.name] = hashlib.sha256(data).hexdigest()
        (dest / file.name).write_bytes(data)
    if len(hashes) != 5:
        raise ValueError(f"Ожидались пять синтетических PDF в {source}")
    return hashes


def _validation(folder: Path, report: Report) -> None:
    """Сверяет ID, проверку, список и текст в трёх представлениях одного прогона."""
    saved = Report.model_validate_json((folder / "findings.json").read_bytes())
    if saved != report:
        raise ValueError("JSON расходится с отчётом прогона")
    expected = Counter((f.id, f.check_id, f.bucket, f.message) for f in saved.findings)
    with (folder / "findings.csv").open(encoding="utf-8-sig", newline="") as file:
        csv_rows = Counter(
            (row["id"], row["check_id"], row["bucket"], row["message"])
            for row in csv.DictReader(file, delimiter=";")
        )
    html = (folder / "report.html").read_text(encoding="utf-8")
    html_rows = Counter(
        (ident, key, bucket, unescape(message))
        for bucket, section in re.findall(r'data-bucket="([^"]+)">(.*?)</section>', html, re.S)
        for article in re.findall(r"<article\b[^>]*>.*?</article>", section, re.S)
        for ident, key, message in re.findall(
            r'data-id="([^"]+)" data-check="([^"]+)"[^>]*>\s*<h4>(.*?)</h4>', article, re.S
        )
    )
    if csv_rows != expected or html_rows != expected:
        raise ValueError(f"Списки JSON, CSV и HTML расходятся: {expected}, {csv_rows}, {html_rows}")
    pages = re.findall(r'src="(pages/[^"]+)"', html)
    if not pages or any(not (folder / page).is_file() for page in pages):
        raise ValueError("В HTML отсутствуют изображения оснований")


def _run_case(name: str, scratch: Path, out: Path, rules_path: Path) -> dict[str, Any]:
    """Прогоняет PDF со штатными стадиями, подставляя синтетические ответы."""
    folder = scratch / name
    source_hashes = _pdfs(Path("data/synthetic") / name, folder)
    answers = _answers(name)

    def reply(request: llm.Request) -> Any:
        key = re.sub(r":[0-9a-f]{8}(?=:|$)", "", request.tag)
        if key not in answers:
            raise ValueError(f"{name}: нет синтетического ответа для {request.tag}")
        return request.schema.model_validate(answers[key])

    with (
        patch.object(socket.socket, "connect", _forbid_network),
        patch.object(socket.socket, "connect_ex", _forbid_network),
        patch.dict(
            os.environ,
            {
                "CACHE_DIR": str(scratch / "cache"),
                "LLM_API_KEY": "",
                "LLM_MODEL": "",
            },
        ),
        patch.object(llm, "journal_path", return_value=scratch / "calls.jsonl"),
        patch.object(llm, "ask_all", side_effect=lambda requests: [reply(req) for req in requests]),
        patch.object(ocr, "engine", return_value=Mock(read=Mock(return_value=[]))),
    ):
        report = pipeline.run(folder, scratch / "run", rules_path=rules_path)
    run_dir = scratch / "run" / report.kit_id
    _validation(run_dir, report)

    found = Counter(f.check_id for f in report.findings if f.bucket == "findings")
    if CASES[name] - found:
        raise ValueError(f"{name}: в отчёте отсутствуют эталонные записи {CASES[name] - found}")
    dest = out / name
    dest.mkdir()
    for filename in ("findings.json", "findings.csv", "report.html", "extracted.html"):
        shutil.copyfile(run_dir / filename, dest / filename)
    shutil.copytree(run_dir / "pages", dest / "pages")
    return {
        "pdf_sha256": source_hashes,
        "prepared_fin_sha256": hashlib.sha256((folder / "fin_report.pdf").read_bytes()).hexdigest(),
        "kit_id": report.kit_id,
        "findings": dict(
            Counter(row.check_id for row in report.findings if row.bucket == "findings")
        ),
        "manual": dict(Counter(row.check_id for row in report.findings if row.bucket == "manual")),
        "silent": dict(Counter(row.check_id for row in report.silent)),
        "skipped": [row.model_dump() for row in report.skipped],
    }


def main() -> None:
    """Пишет отчёты и фиксирует версию, правила и причины пропуска."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True)
    rules_path = Path("rules/rules.yaml")
    rules = load_rules(rules_path)
    manifest: dict[str, Any] = {
        "input_mode": "PDF с синтетическими ответами модели и без OCR",
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "rules": rules_path.as_posix(),
        "answers_sha256": hashlib.sha256(Path("tests/e2e/answers.yaml").read_bytes()).hexdigest(),
        "rules_sha256": hashlib.sha256(rules_path.read_bytes()).hexdigest(),
        "checks": {
            name: {"mode": conf.mode, "configured_bucket": conf.bucket}
            for name in sorted(REGISTRY)
            for conf in [rules.checks.get(name, RuleConfig())]
        },
        "cases": {},
    }
    with TemporaryDirectory(prefix="report-drafts-", dir=out) as temp:
        for name in CASES:
            manifest["cases"][name] = _run_case(name, Path(temp), out, rules_path)
            print(name, manifest["cases"][name]["findings"], manifest["cases"][name]["manual"])
    shutil.copyfile("docs/report_review_10_2.md", out / "README.md")
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
