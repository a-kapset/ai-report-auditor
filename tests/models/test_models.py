import hashlib
import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from auditor.models import (
    BBox,
    Compared,
    Evidence,
    Finding,
    Kit,
    NormRef,
    Sourced,
    doc_id_for,
    kit_id_for,
    validate_ready,
)
from tests.factories import make_kit
from tests.fixtures.make_kits import build

FIXTURES = Path(__file__).parents[1] / "fixtures"
EVIDENCE = Evidence(doc_id="00000001", page=1, quote="Итого 3 000,00", channel="text")


def side(label: str = "Сумма в акте", evidence: Evidence | None = EVIDENCE) -> Compared:
    return Compared(label=label, value="3 000,00" if evidence else None, evidence=evidence)


def draft(**fields) -> Finding:
    """Замечание в том виде, в каком его возвращает проверка: поля реестра пусты."""
    values: dict[str, Any] = {
        "check_id": "B01_totals",
        "message": "Итог акта не совпадает с суммой счёта.",
        "confidence": 0.9,
        "compared": [side(), side("Сумма в счёте")],
    }
    return Finding(**(values | fields))


def ready(**fields) -> Finding:
    """Замечание после реестра: все поля заполнены."""
    values: dict[str, Any] = {
        "id": "f-1",
        "type": "B",
        "severity": "high",
        "bucket": "findings",
        "norm": NormRef(source="contract", ref="п. 2.1", quote="Цена договора"),
    }
    return draft(**(values | fields))


def sourced_fields(model: BaseModel) -> Iterator[Sourced]:
    """Обходит модель и выдаёт все вложенные значения Sourced."""
    for name in type(model).model_fields:
        value = getattr(model, name)
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, Sourced):
                yield item
            elif isinstance(item, BaseModel):
                yield from sourced_fields(item)


# --- Сериализация ---


def test_kit_with_documents_roundtrips_json_losslessly():
    """Kit вместе с документами проходит JSON без потерь."""
    kit = make_kit()

    restored = Kit.model_validate_json(kit.model_dump_json())

    assert restored == kit
    assert restored.documents[0].pages[0].lines


def test_decimal_written_as_string_read_as_decimal():
    """Decimal пишется строкой и читается как Decimal."""
    kit = make_kit()

    raw = json.loads(kit.model_dump_json())["act_rows"][0]["fact_amount"]["value"]
    amount = Kit.model_validate_json(kit.model_dump_json()).act_rows[0].fact_amount.value

    assert isinstance(raw, str)
    assert isinstance(amount, Decimal)
    assert amount == Decimal(raw)


# --- Sourced ---


@pytest.mark.parametrize(
    "fields",
    [
        {"value": Decimal("1"), "raw": "1", "evidence": None, "status": "grounded"},
        {"value": None, "raw": "1", "evidence": EVIDENCE, "status": "grounded"},
        {"value": None, "raw": "1", "evidence": EVIDENCE, "status": "ungrounded"},
        {"value": Decimal("1"), "raw": None, "evidence": None, "status": "ungrounded"},
        {"value": Decimal("1"), "raw": None, "evidence": None, "status": "absent"},
        {"value": None, "raw": "1", "evidence": None, "status": "absent"},
        {"value": None, "raw": None, "evidence": EVIDENCE, "status": "absent"},
    ],
    ids=[
        "grounded без основания",
        "grounded без значения",
        "ungrounded с основанием",
        "ungrounded без исходного текста",
        "absent со значением",
        "absent с исходным текстом",
        "absent с основанием",
    ],
)
def test_sourced_with_broken_invariant_rejected(fields):
    """Sourced с нарушенным инвариантом отклоняется."""
    with pytest.raises(ValidationError):
        Sourced[Decimal](**fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"value": Decimal("1"), "raw": "1", "evidence": EVIDENCE, "status": "grounded"},
        {"value": Decimal("1"), "raw": "1", "evidence": None, "status": "ungrounded"},
        {"value": None, "raw": "1", "evidence": None, "status": "ungrounded"},
        {"value": None, "raw": None, "evidence": None, "status": "absent"},
    ],
    ids=["grounded", "ungrounded со значением", "ungrounded без значения", "absent"],
)
def test_sourced_in_valid_state_created(fields):
    """Sourced в допустимом состоянии создаётся."""
    assert Sourced[Decimal](**fields).status == fields["status"]


# --- Evidence ---


@pytest.mark.parametrize("channel", ["ocr", "vlm"])
def test_image_evidence_without_bbox_rejected(channel):
    """Основание с картинки без рамки отклоняется."""
    with pytest.raises(ValidationError):
        Evidence(doc_id="00000001", page=1, quote="12:200", channel=channel)


@pytest.mark.parametrize("channel", ["ocr", "vlm"])
def test_image_evidence_with_bbox_created(channel):
    """Основание с картинки с рамкой создаётся."""
    bbox = BBox(x0=10, y0=10, x1=50, y1=20)

    assert (
        Evidence(doc_id="00000001", page=1, quote="12:200", channel=channel, bbox=bbox).bbox == bbox
    )


def test_text_layer_evidence_needs_no_bbox():
    """Основание из текстового слоя рамки не требует."""
    assert EVIDENCE.bbox is None


# --- Finding ---


def test_finding_without_any_evidence_rejected():
    """Замечание без единого основания отклоняется."""
    with pytest.raises(ValidationError):
        draft(compared=[side(evidence=None), side("Сумма в счёте", evidence=None)])


def test_conflict_finding_with_one_side_rejected():
    """Замечание-противоречие с одной стороной отклоняется."""
    with pytest.raises(ValidationError):
        draft(compared=[side()], norm=NormRef(source="inconsistency", ref=None, quote=None))


def test_finding_without_registry_fields_created_but_not_ready():
    """Замечание без полей реестра создаётся, но не готово."""
    problems = validate_ready(draft())

    for field in ("id", "type", "severity", "bucket", "norm"):
        assert any(field in problem for problem in problems), field


def test_finding_with_all_fields_is_ready():
    """Замечание со всеми полями готово."""
    assert validate_ready(ready()) == []


def test_conflict_with_one_side_after_registry_not_ready():
    # Реестр подставляет норму через model_copy, без валидации модели.
    """Противоречие с одной стороной после реестра не готово."""
    one_sided = ready(compared=[side()])
    finding = one_sided.model_copy(
        update={"norm": NormRef(source="inconsistency", ref=None, quote=None)}
    )

    assert validate_ready(finding)


def test_conflict_with_second_side_not_found_is_ready():
    """Противоречие со второй стороной «не найдено» готово."""
    not_found = Compared(label="Первичка, с. 4–18", value=None, evidence=None)
    finding = ready(
        compared=[side(), not_found],
        norm=NormRef(source="inconsistency", ref=None, quote=None),
    )

    assert validate_ready(finding) == []


# --- Идентификаторы ---


def test_doc_id_is_first_8_sha256_chars_of_file():
    """doc_id это первые 8 знаков sha256 файла."""
    data = b"%PDF-1.7 sample"

    assert doc_id_for(data) == hashlib.sha256(data).hexdigest()[:8]


def test_kit_id_does_not_depend_on_document_order():
    """kit_id не зависит от порядка документов."""
    ids = ["bbbbbbbb", "aaaaaaaa", "cccccccc"]
    expected = hashlib.sha256(b"aaaaaaaabbbbbbbbcccccccc").hexdigest()[:8]

    assert kit_id_for(ids) == expected
    assert kit_id_for(reversed(ids)) == expected


def test_kit_id_built_from_its_documents():
    """kit_id комплекта построен по его документам."""
    kit = make_kit()

    assert kit.kit_id == kit_id_for(doc.doc_id for doc in kit.documents)


# --- Общие фикстуры ---


@pytest.mark.parametrize("name", ["kit_min.json", "kit_err.json"])
def test_fixture_read_into_kit(name):
    """Фикстура читается в Kit."""
    kit = Kit.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))

    assert kit.documents


def test_fixtures_match_what_script_writes():
    """Фикстуры совпадают с тем, что пишет скрипт."""
    for name, text in build().items():
        assert (FIXTURES / name).read_text(encoding="utf-8") == text, name


def test_kit_min_has_entity_of_each_kind_and_one_image():
    # Первички две: платёжное поручение и бухгалтерская справка, на которую
    # ссылается LaborStatement. Остальных сущностей по одной.
    """В kit_min есть сущность каждого вида и одно изображение."""
    kit = Kit.model_validate_json((FIXTURES / "kit_min.json").read_text(encoding="utf-8"))
    entities = [
        kit.work_items,
        kit.act_rows,
        kit.fin_rows,
        kit.primary_docs,
        kit.labor_statements,
        kit.sections,
        kit.figures,
    ]

    assert all(items for items in entities)
    assert {doc.kind for doc in kit.primary_docs} == {"payment_order", "labor_statement"}
    assert kit.links
    assert sum(len(page.images) for doc in kit.documents for page in doc.pages) == 1


def test_act_total_disagrees_with_invoice_only_in_kit_err():
    """Итог акта расходится со счётом только в kit_err."""
    totals = {}
    for name in ("kit_min.json", "kit_err.json"):
        kit = Kit.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))
        by_kind = {header.kind: header.total.value for header in kit.headers}
        totals[name] = (by_kind["act"], by_kind["invoice"])

    assert totals["kit_min.json"][0] == totals["kit_min.json"][1]
    assert totals["kit_err.json"][0] != totals["kit_err.json"][1]


def test_kit_min_and_kit_err_have_different_ids():
    # Счета в комплектах различаются текстом, значит и doc_id, и kit_id разные.
    """У kit_min и kit_err разные идентификаторы."""
    ids = {
        Kit.model_validate_json((FIXTURES / name).read_text(encoding="utf-8")).kit_id
        for name in ("kit_min.json", "kit_err.json")
    }

    assert len(ids) == 2


def test_evidence_quotes_exist_in_lines_of_their_document():
    """Цитаты оснований есть в строках своего документа."""
    kit = make_kit()
    pages = {
        (doc.doc_id, page.number): " ".join(line.text for line in page.lines)
        for doc in kit.documents
        for page in doc.pages
    }
    entities = [
        *kit.headers,
        *kit.work_items,
        *kit.act_rows,
        *kit.fin_rows,
        *kit.primary_docs,
        *kit.labor_statements,
        *kit.sections,
        *kit.figures,
    ]

    for entity in entities:
        for value in sourced_fields(entity):
            if value.status == "grounded":
                assert value.evidence is not None
                assert value.evidence.quote in pages[(value.evidence.doc_id, value.evidence.page)]
