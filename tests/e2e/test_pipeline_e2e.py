"""Два синтетических комплекта от PDF до списка «Замечания» в HTML."""

import re
import socket
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from auditor import llm, pipeline
from auditor.ingest import ocr
from auditor.models import Finding, Kit
from eval.gen.build import build_kit
from eval.gen.catalog import KITS

HERE = Path(__file__).parent
RULES = HERE.parent / "fixtures" / "rules_on.yaml"


def replay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> None:
    def offline(*args, **kwargs):
        pytest.fail("Сквозной тест не должен выходить в сеть")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setattr(llm, "journal_path", lambda: tmp_path / "calls.jsonl")
    # Все суммы в текстовом слое. У иллюстрации СО нет нужных для сверки надписей.
    monkeypatch.setattr(ocr, "engine", lambda: Mock(read=Mock(return_value=[])))
    answers = yaml.safe_load((HERE / "answers.yaml").read_text(encoding="utf-8"))
    answers["header:invoice:1"] = answers.pop("invoices")[name]

    def answer(request: llm.Request):
        # В обоих комплектах по одному документу каждого вида, кроме двух платёжек.
        # Их различает номер страницы. Хеш PDF в ключ ответа не входит.
        key = re.sub(r":[0-9a-f]{8}(?=:|$)", "", request.tag)
        assert key in answers, f"Нет записанного ответа для {request.tag}"
        return request.schema.model_validate(answers[key])

    monkeypatch.setattr(llm, "ask_all", lambda requests: [answer(r) for r in requests])


def build_case(folder: Path, name: str) -> None:
    build_kit(KITS[name](), folder)


def audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[list[Finding], str, Decimal]:
    replay(monkeypatch, tmp_path, name)
    folder = tmp_path / name
    build_case(folder, name)
    report = pipeline.run(folder, tmp_path / "out", rules_path=RULES)
    out = tmp_path / "out" / report.kit_id
    kit = Kit.model_validate_json((out / "kit.json").read_bytes())
    # Пустой отчёт не доказывает согласованность, если B01 пропущена.
    assert "B01_totals" not in {skip.check_id for skip in report.skipped}
    assert {"calc_act", "calc_fin", "docref_primary"} <= {link.kind for link in kit.links}
    totals = {
        h.kind: h.total.value
        for h in kit.headers
        if h.total.status == "grounded" and h.total.value is not None
    }
    assert totals["act"] == totals["fin_report"] == Decimal("122500.00")
    html = (out / "report.html").read_text(encoding="utf-8")
    _, marker, tail = html.partition('data-bucket="findings"')
    assert marker, "В report.html отсутствует раздел «Замечания»"
    section = tail.partition("</section>")[0]
    return [f for f in report.findings if f.bucket == "findings"], section, totals["invoice"]


def test_clean_kit_has_no_findings(tmp_path, monkeypatch):
    findings, section, invoice = audit(tmp_path, monkeypatch, "mini_clean")
    assert invoice == Decimal("122500.00")
    assert findings == []
    assert 'class="empty"' in section
    assert "<article" not in section


def test_changed_invoice_total_is_reported(tmp_path, monkeypatch):
    findings, section, invoice = audit(tmp_path, monkeypatch, "mini_invoice_sum")
    assert invoice == Decimal("127500.00")
    [finding] = findings
    assert finding.check_id == "B01_totals"
    assert {side.label: side.value for side in finding.compared} == {
        "Сумма счёта": "127 500,00",
        "Итог акта": "122 500,00",
        "Принято к зачёту по ФО": "122 500,00",
    }
    assert 'data-doc="invoice.pdf"' in section
    assert f'data-id="{finding.id}"' in section
    assert 'data-check="B01_totals"' in section
    assert "127 500,00" in section and "122 500,00" in section
