import logging
from typing import Any

import pytest

from auditor.checks import registry
from auditor.checks.registry import UnknownNormError, check, run
from auditor.config import CommonConfig, Norm, RuleConfig, Rules
from auditor.models import BBox, Compared, Evidence, Finding, Kit, NormRef
from tests.factories import make_kit

NORMS = {
    "old": {
        "n1": Norm(key="n1", source="regulation", ref="п. 5.9", quote="Старая редакция"),
        "gone": Norm(key="gone", source="regulation", absent=True),
    },
    "new": {
        "n1": Norm(key="n1", source="regulation", ref="п. 6.2", quote="Новая редакция"),
        "gone": Norm(key="gone", source="regulation", ref="п. 7.1", quote="Есть в новой"),
    },
}
ON = RuleConfig(mode="on", severity="high", bucket="findings", recommendation="Из настроек.")


@pytest.fixture
def checks(monkeypatch):
    """Пустой реестр: тест регистрирует в нём свои проверки."""
    fresh: dict = {}
    monkeypatch.setattr(registry, "REGISTRY", fresh)
    return fresh


def rules(**configs: RuleConfig) -> Rules:
    return Rules(common=CommonConfig(), checks=configs)


def side(label="Итог акта", value="3 000,00", *, page=1, line=1, channel="text") -> Compared:
    bbox = None if channel == "text" else BBox(x0=0, y0=0, x1=10, y1=10)
    evidence = Evidence(
        doc_id="aaaa1111", page=page, quote=value, channel=channel, line_ids=[line], bbox=bbox
    )
    return Compared(label=label, value=value, evidence=evidence)


def with_position(compared: Compared, position: int) -> Compared:
    return Compared.model_validate(
        {**compared.model_dump(), "entity_id": f"act_row:aaaa1111:{position}"}
    )


def finding(*sides: Compared, **fields: Any) -> Finding:
    values: dict[str, Any] = {
        "check_id": "T01_demo",
        "message": "Итоги расходятся.",
        "confidence": 1.0,
        "compared": list(sides) or [side(), side("Сумма счёта", "3 500,00", line=2)],
    }
    return Finding(**(values | fields))


def register(*found: Finding, needs: tuple[str, ...] = ()) -> None:
    @check(id="T01_demo", type="B", needs=list(needs))
    def demo(kit: Kit, params: dict[str, Any]) -> list[Finding]:
        return list(found)


def with_edition(kit: Kit, edition: str | None) -> Kit:
    return kit.model_copy(
        update={"meta": kit.meta.model_copy(update={"regulation_edition": edition})}
    )


# --- Режимы ---


def test_silent_mode_entry_goes_to_silent_and_log_not_findings(checks, caplog):
    """В режиме silent запись идёт в silent и журнал, но не в замечания."""
    register(finding())

    with caplog.at_level(logging.INFO, logger="auditor.checks"):
        result = run(make_kit(), rules(T01_demo=RuleConfig(mode="silent")), norms=NORMS)

    assert result.findings == []
    assert [item.check_id for item in result.silent] == ["T01_demo"]
    assert any("T01_demo" in record.getMessage() for record in caplog.records)


def test_disabled_check_does_not_run(checks):
    """Выключенная проверка не запускается."""
    calls = []

    @check(id="T01_demo", type="B")
    def demo(kit: Kit, params: dict[str, Any]) -> list[Finding]:
        calls.append(kit.kit_id)
        return [finding()]

    result = run(make_kit(), rules(T01_demo=RuleConfig(mode="off")), norms=NORMS)

    assert (result.findings, result.silent, result.skipped, calls) == ([], [], [], [])


def test_check_without_settings_runs_in_silent_mode(checks):
    """Проверка без настроек работает в режиме silent."""
    register(finding())

    result = run(make_kit(), rules(), norms=NORMS)

    assert result.findings == []
    assert len(result.silent) == 1


# --- Данные из needs ---


def test_without_needs_data_check_skipped_with_reason(checks):
    """Без данных из needs проверка пропущена, причина названа."""
    register(finding(), needs=("invoice",))
    kit = make_kit()
    kit = kit.model_copy(update={"headers": [h for h in kit.headers if h.kind != "invoice"]})

    result = run(kit, rules(T01_demo=ON), norms=NORMS)

    assert result.findings == []
    [skipped] = result.skipped
    assert skipped.check_id == "T01_demo"
    assert "счёт" in skipped.reason


def test_empty_entity_list_counts_as_missing_data(checks):
    """Пустой список сущностей считается отсутствием данных."""
    register(finding(), needs=("act_rows",))
    kit = make_kit().model_copy(update={"act_rows": []})

    [skipped] = run(kit, rules(T01_demo=ON), norms=NORMS).skipped

    assert "акт" in skipped.reason


def test_unknown_name_in_needs_gives_registration_error(checks):
    """Неизвестное имя в needs даёт ошибку при регистрации."""
    with pytest.raises(ValueError, match="no_such_data"):
        register(finding(), needs=("no_such_data",))


def test_settings_parameters_reach_check(checks):
    """Параметры из настроек доходят до проверки."""
    seen = []

    @check(id="T01_demo", type="B")
    def demo(kit: Kit, params: dict[str, Any]) -> list[Finding]:
        seen.append(params)
        return []

    run(
        make_kit(), rules(T01_demo=RuleConfig(mode="on", params={"tolerance": "0.01"})), norms=NORMS
    )

    assert seen == [{"tolerance": "0.01"}]


# --- Поля реестра ---


def test_registry_fields_come_from_decorator_and_settings(checks):
    """Поля реестра берутся из декоратора и настроек."""
    register(finding())

    [item] = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert (item.type, item.severity, item.bucket, item.recommendation) == (
        "B",
        "high",
        "findings",
        "Из настроек.",
    )


def test_check_value_overrides_settings_value(checks):
    """Значение из проверки важнее значения из настроек."""
    register(finding(severity="low", bucket="findings", recommendation="Своя рекомендация."))
    config = RuleConfig(mode="on", severity="high", bucket="manual", recommendation="Из настроек.")

    [item] = run(make_kit(), rules(T01_demo=config), norms=NORMS).findings

    assert (item.severity, item.bucket, item.recommendation) == (
        "low",
        "findings",
        "Своя рекомендация.",
    )


# --- Нормы ---


def test_norm_substituted_with_kit_edition(checks):
    """Норма подставлена с редакцией комплекта."""
    register(finding(norm_key="n1"))

    [item] = run(with_edition(make_kit(), "old"), rules(T01_demo=ON), norms=NORMS).findings

    assert item.norm == NormRef(
        source="regulation", ref="п. 5.9", quote="Старая редакция", edition="old"
    )


def test_unknown_norm_key_gives_error(checks):
    """Неизвестный ключ нормы даёт ошибку."""
    register(finding(norm_key="nope"))

    with pytest.raises(UnknownNormError, match="nope"):
        run(make_kit(), rules(T01_demo=ON), norms=NORMS)


def test_norm_marked_absent_gives_conflict(checks):
    """Норма с пометкой absent даёт противоречие сведений."""
    register(finding(norm_key="gone"))

    [item] = run(with_edition(make_kit(), "old"), rules(T01_demo=ON), norms=NORMS).findings

    assert item.norm is not None and item.norm.source == "inconsistency"


def test_without_norm_key_finding_is_conflict(checks):
    """Без ключа нормы замечание считается противоречием сведений."""
    register(finding())

    [item] = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert item.norm == NormRef(source="inconsistency", ref=None, quote=None)


def test_undefined_edition_takes_new_and_moves_to_manual(checks):
    """Неопределённая редакция берёт новую и уводит в список вручную."""
    register(finding(norm_key="n1"))

    [item] = run(with_edition(make_kit(), None), rules(T01_demo=ON), norms=NORMS).findings

    assert item.norm is not None and item.norm.ref == "п. 6.2"
    assert item.bucket == "manual"
    assert "редакция регламента не определена" in item.message


# --- Отпечатки ---


def test_two_runs_give_same_fingerprints(checks):
    """Два прогона дают одинаковые отпечатки."""
    register(finding(), finding(side("Строка", "1", line=5), side("Строка", "2", line=6)))

    first = [item.id for item in run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings]
    second = [item.id for item in run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings]

    assert first == second
    assert all(first)


def test_two_findings_on_one_page_get_different_fingerprints(checks):
    """Две находки на одной странице получают разные отпечатки."""
    invoice = side("Сумма счёта", "3 500,00", line=9)
    register(finding(side(line=3), invoice), finding(side(line=4), invoice))

    found = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert len({item.id for item in found}) == 2


def test_findings_with_same_fingerprint_merge(checks):
    """Находки с одинаковым отпечатком склеиваются."""
    register(finding(), finding(message="Тот же случай другими словами."))

    assert len(run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings) == 1


@pytest.mark.parametrize("side_index", [0, 1], ids=["first-side", "second-side"])
def test_two_items_on_one_physical_row_keep_different_fingerprints(checks, side_index: int):
    """Две позиции на одной физической строке сохраняют разные отпечатки."""

    def for_position(position: int) -> Finding:
        sides = [side(line=5), side("Стоимость строки", "3 500,00", line=9)]
        sides[side_index] = with_position(sides[side_index], position)
        return finding(*sides)

    register(for_position(1), for_position(1), for_position(2))

    found = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert len(found) == 2
    assert found[0].id != found[1].id
    assert [item.compared[side_index].model_dump()["entity_id"] for item in found] == [
        "act_row:aaaa1111:1",
        "act_row:aaaa1111:2",
    ]


def test_one_entity_on_different_rows_keeps_different_fingerprints(checks):
    """Одна сущность на разных строках сохраняет разные отпечатки."""
    invoice = side("Сумма счёта", "3 500,00", line=9)
    register(
        finding(with_position(side(line=3), 1), invoice),
        finding(with_position(side(line=4), 1), invoice),
    )

    found = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert len(found) == 2
    assert found[0].id != found[1].id


def test_without_entity_id_previous_fingerprint_kept(checks):
    """Без id сущности сохраняется прежний отпечаток."""
    explicit_null = Compared.model_validate({**side().model_dump(), "entity_id": None})
    register(finding(), finding(explicit_null, side("Сумма счёта", "3 500,00", line=2)))

    [item] = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert item.id == "T01_demo:540d494ebaab"


# --- Уверенность и проверка готового замечания ---


def test_confidence_multiplied_by_worst_channel_factor(checks):
    """Уверенность умножается на коэффициент худшего канала."""
    register(finding(side(channel="ocr"), side("Сумма счёта", "3 500,00", line=2), confidence=0.9))
    factor = CommonConfig().channel_factor["ocr"]

    [item] = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert item.confidence == pytest.approx(0.9 * factor)


def test_low_confidence_moves_to_manual_list(checks):
    """Низкая уверенность уводит в список вручную."""
    register(finding(confidence=0.3, bucket="findings"))

    [item] = run(make_kit(), rules(T01_demo=ON), norms=NORMS).findings

    assert item.bucket == "manual"


def test_not_ready_finding_excluded_from_report_and_logged(checks, caplog):
    # Без ключа нормы реестр делает замечание противоречием, а у него одна сторона.
    """Неготовое замечание не попадает в отчёт и пишется в журнал."""
    register(finding(side()))

    with caplog.at_level(logging.ERROR, logger="auditor.checks"):
        result = run(make_kit(), rules(T01_demo=ON), norms=NORMS)

    assert result.findings == []
    assert any("T01_demo" in record.getMessage() for record in caplog.records)
