"""Подмена стадий конвейера для тестов задачи 1.4.

Тесты получают помощников только через фикстуры и не импортируют этот модуль:
так они не зависят от режима импорта pytest.

Стадии других ролей подменяются функциями, которые возвращают заранее заданные
данные и запоминают, что получили. Настоящими остаются только `pipeline`, `cli`
и `report` задачи 1.4.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pytest

from auditor import checks, classify, config, extract, ingest, match
from auditor.config import CommonConfig, Rules
from auditor.models import (
    Compared,
    Evidence,
    Finding,
    Kit,
    Link,
    ParsedDocument,
    Segment,
    SkippedCheck,
)

KIT_MIN = Path(__file__).parents[1] / "fixtures" / "kit_min.json"

LINK = Link(
    kind="calc_act",
    left_id="work_item:00000000:1",
    right_id="act_row:00000000:1",
    method="number",
    score=1.0,
)


class FakeRules(Rules):
    """Настоящие настройки по умолчанию и путь файла, который передал конвейер."""

    path: Path | None = None


@dataclass
class FakeCheckResult:
    findings: list[Finding] = field(default_factory=list)
    silent: list[Finding] = field(default_factory=list)
    skipped: list[SkippedCheck] = field(default_factory=list)


@dataclass
class FakeStages:
    kit: Kit
    links: list[Link]
    result: FakeCheckResult = field(default_factory=FakeCheckResult)
    extraction_allowed: bool = True
    parsed_paths: list[Path] = field(default_factory=list)
    extracted_docs: list[ParsedDocument] = field(default_factory=list)
    checked_kit: Kit | None = None
    checked_rules: Any = None

    def _forbid(self, stage: str) -> None:
        if not self.extraction_allowed:
            raise AssertionError(f"стадия {stage} не должна запускаться")

    def load_rules(self, path: Path | None) -> FakeRules:
        return FakeRules(common=CommonConfig(), checks={}, path=path)

    def parse(self, path: Path) -> ParsedDocument:
        self._forbid("ingest.parse")
        self.parsed_paths.append(path)
        return ParsedDocument(
            doc_id=f"{len(self.parsed_paths):08d}", path=path, sha256="0" * 64, pages=[]
        )

    def split(self, docs: list[ParsedDocument]) -> list[Segment]:
        self._forbid("classify.split")
        return []

    def extract(self, docs: list[ParsedDocument], segments: list[Segment]) -> Kit:
        self._forbid("extract.run")
        self.extracted_docs = list(docs)
        return self.kit

    def link(self, kit: Kit) -> list[Link]:
        self._forbid("match.link")
        return list(self.links)

    def check(self, kit: Kit, rules: Any) -> FakeCheckResult:
        self.checked_kit = kit
        self.checked_rules = rules
        return self.result


def build_finding(
    doc_id: str,
    page: int,
    *,
    finding_id: str,
    bucket: Literal["findings", "manual"] = "findings",
    message: str = "Итог акта не совпадает с суммой счёта.",
) -> Finding:
    """Собирает готовое замечание с одной стороной сравнения на заданной странице."""
    return Finding(
        id=finding_id,
        check_id="X00_demo",
        type="B",
        message=message,
        recommendation="Сверьте итоговые суммы.",
        severity="high",
        bucket=bucket,
        confidence=0.9,
        compared=[
            Compared(
                label="Сумма в акте",
                value="100,00",
                evidence=Evidence(doc_id=doc_id, page=page, quote="Итого 100,00", channel="text"),
            ),
            Compared(label="Сумма в счёте", value="90,00", evidence=None),
        ],
    )


@pytest.fixture
def kit_min_path() -> Path:
    return KIT_MIN


@pytest.fixture
def kit_min() -> Kit:
    return Kit.model_validate_json(KIT_MIN.read_text(encoding="utf-8"))


@pytest.fixture
def link() -> Link:
    return LINK


@pytest.fixture
def make_finding() -> Callable[..., Finding]:
    return build_finding


@pytest.fixture
def stages(monkeypatch: pytest.MonkeyPatch, kit_min: Kit) -> FakeStages:
    """Подменяет все стадии, кроме отчёта, и чтение настроек."""
    monkeypatch.setenv("LLM_MODEL", "test-model")
    fake = FakeStages(kit=kit_min.model_copy(update={"links": []}), links=[LINK])
    monkeypatch.setattr(config, "load_rules", fake.load_rules, raising=False)
    monkeypatch.setattr(ingest, "parse", fake.parse, raising=False)
    monkeypatch.setattr(classify, "split", fake.split, raising=False)
    monkeypatch.setattr(extract, "run", fake.extract, raising=False)
    monkeypatch.setattr(match, "link", fake.link, raising=False)
    monkeypatch.setattr(checks, "run", fake.check, raising=False)
    return fake


@pytest.fixture
def kit_dir(tmp_path: Path) -> Path:
    """Папка комплекта: два PDF в корне, один во вложенной папке и один не PDF."""
    root = tmp_path / "kit"
    (root / "contract").mkdir(parents=True)
    for name in ("act.pdf", "invoice.PDF", "contract/tz.pdf"):
        (root / name).write_bytes(b"%PDF-1.4 fake")
    (root / "notes.txt").write_text("не PDF", encoding="utf-8")
    return root
