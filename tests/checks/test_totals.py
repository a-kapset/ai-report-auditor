from decimal import Decimal, InvalidOperation
from itertools import permutations
from pathlib import Path

import pytest

from auditor import checks
from auditor.checks import registry
from auditor.config import RuleConfig, Rules, load_rules
from auditor.models import BBox, DocHeader, Kit
from tests.factories import absent, grounded, make_kit, rules_silent, ungrounded

FIXTURES = Path(__file__).parents[1] / "fixtures"
RULES_ON = load_rules(FIXTURES / "rules_on.yaml")
CHECK_ID = "B01_totals"
NO_NORMS = {"old": {}, "new": {}}


def load_kit(name: str) -> Kit:
    return Kit.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))


def header(kit: Kit, kind: str) -> DocHeader:
    return next(item for item in kit.headers if item.kind == kind)


def update_header(kit: Kit, header_kind: str, **fields: object) -> Kit:
    headers = [
        item.model_copy(update=fields) if item.kind == header_kind else item for item in kit.headers
    ]
    return kit.model_copy(update={"headers": headers})


def with_totals(act: str = "100.00", invoice: str = "100.00", accepted: str = "100.00") -> Kit:
    kit = make_kit()
    for kind, total in (("act", act), ("invoice", invoice), ("fin_report", accepted)):
        kit = update_header(
            kit, kind, total=grounded(Decimal(total), doc_id=header(kit, kind).doc_id)
        )
    return kit


def run_b01(kit: Kit, rules: Rules = RULES_ON) -> checks.CheckResult:
    isolated_rules = rules.model_copy(deep=True)
    for check_id in registry.REGISTRY:
        if check_id != CHECK_ID:
            isolated_rules.checks[check_id] = RuleConfig(mode="off")
    return checks.run(kit, isolated_rules, norms=NO_NORMS)


def test_consistent_kit_has_no_findings() -> None:
    """На согласованном комплекте замечаний нет."""
    result = checks.run(load_kit("kit_min.json"), RULES_ON, norms=NO_NORMS)

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


def test_kit_err_gives_one_b01_finding_with_all_three_evidences() -> None:
    """На kit_err одно замечание B01 со всеми тремя основаниями."""
    kit = load_kit("kit_err.json")

    [found] = checks.run(kit, RULES_ON, norms=NO_NORMS).findings

    assert found.check_id == CHECK_ID
    participating = [header(kit, kind) for kind in ("invoice", "act", "fin_report")]
    assert [side.value for side in found.compared] == ["3 500,00", "3 000,00", "3 000,00"]
    assert [side.evidence for side in found.compared] == [
        item.total.evidence for item in participating
    ]
    assert [side.entity_id for side in found.compared] == [item.id for item in participating]
    assert (
        found.norm_key is None and found.norm is not None and found.norm.source == "inconsistency"
    )
    assert (found.severity, found.bucket) == ("high", "findings")


def test_working_settings_put_discrepancy_into_silent() -> None:
    """В рабочих настройках расхождение попадает в silent."""
    kit = load_kit("kit_err.json")

    result = checks.run(kit, rules_silent(), norms=NO_NORMS)

    assert (result.findings, result.skipped) == ([], [])
    assert [found.check_id for found in result.silent] == [CHECK_ID]
    assert result.silent == checks.run(kit, RULES_ON, norms=NO_NORMS).findings


def test_checks_upd_instead_of_act() -> None:
    """Сверяет УПД вместо акта."""
    kit = update_header(with_totals(invoice="120.00"), "act", kind="upd")

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert found.compared[0].evidence == header(kit, "invoice").total.evidence
    assert found.compared[1].label == "Итог УПД"
    assert found.compared[1].evidence == header(kit, "upd").total.evidence


@pytest.mark.parametrize("accepted", ["100.00", "120.00"])
def test_checks_act_and_fin_report_without_invoice(accepted: str) -> None:
    """Сверяет акт и финансовый отчёт без счёта."""
    kit = with_totals(accepted=accepted)
    kit = kit.model_copy(
        update={"headers": [item for item in kit.headers if item.kind != "invoice"]}
    )

    result = run_b01(kit)

    assert result.skipped == []
    if accepted == "100.00":
        assert result.findings == []
    else:
        [found] = result.findings
        assert found.check_id == CHECK_ID
        assert [side.evidence for side in found.compared] == [
            header(kit, "act").total.evidence,
            header(kit, "fin_report").total.evidence,
        ]


@pytest.mark.parametrize("invoice", ["100.00", "120.00"])
def test_old_fin_report_form_checks_only_act_and_invoice(invoice: str) -> None:
    """При старой форме ФО сверяет только акт и счёт."""
    kit = with_totals(invoice=invoice)
    kit = update_header(
        kit,
        "fin_report",
        total=absent(),
        fact_total=grounded(Decimal("999.00")),
        plan_total=grounded(Decimal("888.00")),
    )

    result = run_b01(kit)

    assert result.skipped == []
    if invoice == "100.00":
        assert result.findings == []
    else:
        [found] = result.findings
        assert found.check_id == CHECK_ID
        assert [side.evidence for side in found.compared] == [
            header(kit, "act").total.evidence,
            header(kit, "invoice").total.evidence,
        ]


@pytest.mark.parametrize("kind", ["act", "invoice", "fin_report"])
def test_skips_ungrounded_total_even_with_filled_value(kind: str) -> None:
    """Пропускает ungrounded итог даже с заполненным value."""
    kit = update_header(with_totals(), kind, total=ungrounded("999,00", Decimal("999.00")))

    result = run_b01(kit)

    assert (result.findings, result.skipped) == ([], [])


def test_invoice_total_with_act_quote_gives_no_false_discrepancy() -> None:
    """Итог счёта с цитатой из акта не создаёт ложное расхождение."""
    kit = load_kit("kit_min.json")
    kit = update_header(kit, "invoice", total=kit.act_rows[0].price)

    assert not run_b01(Kit.model_validate_json(kit.model_dump_json())).findings


def test_outside_fin_report_pages_only_its_total_skipped() -> None:
    """Вне страниц ФО пропускается только его итог."""
    kit = load_kit("kit_err.json")
    kit = update_header(kit, "fin_report", page_from=2)

    [item] = run_b01(Kit.model_validate_json(kit.model_dump_json())).findings

    assert [side.entity_id for side in item.compared] == [
        header(kit, kind).id for kind in ("act", "invoice")
    ]


def test_without_confirmed_act_total_checks_invoice_and_fin_report() -> None:
    """Без подтверждённого итога акта сверяет счёт и ФО."""
    kit = with_totals(invoice="120.00")
    kit = update_header(kit, "act", total=ungrounded("999,00", Decimal("999.00")))

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert [side.evidence for side in found.compared] == [
        header(kit, "invoice").total.evidence,
        header(kit, "fin_report").total.evidence,
    ]


@pytest.mark.parametrize(
    ("missing", "reason"),
    [("act_rows", "нет строк акта или УПД"), ("fin_rows", "нет строк финансовой таблицы")],
)
def test_without_required_rows_registry_records_skip_reason(missing: str, reason: str) -> None:
    """Без обязательных строк реестр фиксирует причину пропуска."""
    kit = with_totals(invoice="120.00").model_copy(update={missing: []})

    result = run_b01(kit)

    assert result.findings == []
    [skipped] = result.skipped
    assert (skipped.check_id, skipped.reason) == (CHECK_ID, reason)


def test_lack_of_confirmed_fields_does_not_create_needs_skip() -> None:
    """Недостаток подтверждённых полей не создаёт пропуск needs."""
    kit = update_header(with_totals(invoice="120.00"), "act", total=absent())
    kit = update_header(kit, "fin_report", total=ungrounded("120,00", Decimal("120.00")))

    result = run_b01(kit)

    assert (result.findings, result.silent, result.skipped) == ([], [], [])


def test_checks_same_currency_pair_with_third_side_in_other_currency() -> None:
    """Сверяет пару одной валюты при третьей стороне в другой валюте."""
    kit = update_header(with_totals(invoice="120.00", accepted="130.00"), "invoice", currency="CNY")

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert [side.evidence for side in found.compared] == [
        header(kit, "act").total.evidence,
        header(kit, "fin_report").total.evidence,
    ]


def test_different_currency_amounts_give_no_finding() -> None:
    """Суммы разных валют не дают замечания."""
    kit = update_header(with_totals(invoice="120.00"), "invoice", currency="CNY")

    result = run_b01(kit)

    assert (result.findings, result.skipped) == ([], [])


@pytest.mark.parametrize(("invoice", "count"), [("100.01", 0), ("100.02", 1)])
def test_kopeck_tolerance_boundary_is_inclusive(invoice: str, count: int) -> None:
    """Граница копеечного допуска включительна."""
    assert len(run_b01(with_totals(invoice=invoice)).findings) == count


def test_fractional_digits_after_kopecks_counted_in_tolerance_comparison() -> None:
    """Дробные разряды после копеек учитываются при сравнении с допуском."""
    kit = with_totals(invoice="100.01" + "0" * 28 + "1")

    [found] = run_b01(kit).findings

    assert found.compared[0].value == "100,01" + "0" * 28 + "1"


def test_money_tolerance_can_be_changed_in_config() -> None:
    """Денежный допуск можно изменить в конфигурации."""
    kit = with_totals(invoice="100.50")
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID].params["tolerance"] = "0.50"

    assert len(run_b01(kit).findings) == 1
    assert run_b01(kit, rules).findings == []


@pytest.mark.parametrize("invalid", ["0,01", "abc", ""])
def test_invalid_tolerance_gives_clear_error(invalid: str) -> None:
    """Некорректный допуск даёт понятную ошибку."""
    rules = RULES_ON.model_copy(deep=True)
    rules.checks[CHECK_ID].params["tolerance"] = invalid

    with pytest.raises(ValueError, match=r'B01.*"0\.01"') as error:
        run_b01(with_totals(), rules)

    assert isinstance(error.value.__cause__, InvalidOperation)


def test_three_totals_require_pairwise_agreement_within_tolerance() -> None:
    """Три итога требуют попарного согласия в пределах допуска."""
    kit = with_totals(act="100.00", invoice="99.99", accepted="100.01")

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert [side.value for side in found.compared] == ["99,99", "100,01"]
    assert [side.evidence for side in found.compared] == [
        header(kit, "invoice").total.evidence,
        header(kit, "fin_report").total.evidence,
    ]


def test_three_different_totals_give_one_finding_with_all_evidence() -> None:
    """Три разных итога дают одно замечание со всеми основаниями."""
    kit = with_totals(invoice="120.00", accepted="130.00")

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert [side.value for side in found.compared] == ["100,00", "120,00", "130,00"]


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("act", "invoice", "accepted", "order"),
    [
        ("100.03", "100.00", "100.01", ("act", "invoice", "fin_report")),
        ("100.01", "100.03", "100.00", ("invoice", "act", "fin_report")),
        ("100.00", "100.01", "100.03", ("fin_report", "act", "invoice")),
    ],
)
def test_first_side_is_the_one_disagreeing_with_two_agreed_totals(
    mode: str, act: str, invoice: str, accepted: str, order: tuple[str, str, str]
) -> None:
    """Первой идёт сторона, расходящаяся с двумя согласованными итогами."""
    kit = with_totals(act=act, invoice=invoice, accepted=accepted)
    rules = RULES_ON if mode == "on" else rules_silent()
    expected = [header(kit, kind) for kind in order]
    fingerprints = set()
    for ordered in permutations(kit.headers):
        result = run_b01(kit.model_copy(update={"headers": list(ordered)}), rules)

        [found] = result.findings if mode == "on" else result.silent
        assert not (result.silent if mode == "on" else result.findings)
        assert [side.entity_id for side in found.compared] == [item.id for item in expected]
        assert [side.evidence for side in found.compared] == [
            item.total.evidence for item in expected
        ]
        fingerprints.add(found.id)
    assert len(fingerprints) == 1


@pytest.mark.parametrize("accepted", ["100.00", "130.00"])
def test_finding_and_fingerprint_ignore_header_order(accepted: str) -> None:
    """Замечание и отпечаток не зависят от порядка шапок."""
    kit = with_totals(invoice="120.00", accepted=accepted)
    [expected] = run_b01(kit).findings

    assert expected.check_id == CHECK_ID
    assert expected.id.startswith(f"{CHECK_ID}:")
    for ordered in permutations(kit.headers):
        reordered = kit.model_copy(update={"headers": list(ordered)})
        assert run_b01(reordered).findings == [expected]


@pytest.mark.parametrize("confirmed", [True, False])
def test_does_not_pick_invoice_arbitrarily_from_two_documents(confirmed: bool) -> None:
    """Счёт не выбирается произвольно из двух документов."""
    kit = with_totals(invoice="120.00")
    invoice = header(kit, "invoice")
    second_invoice = invoice.model_copy(
        update={
            "id": "header:second:invoice",
            "total": invoice.total if confirmed else ungrounded("120,00", Decimal("120.00")),
        }
    )
    kit = kit.model_copy(update={"headers": [*kit.headers, second_invoice]})

    assert run_b01(kit).findings == []


@pytest.mark.parametrize("mode", ["on", "silent"])
@pytest.mark.parametrize(
    ("channel", "with_lines", "bucket"),
    [("ocr", True, "findings"), ("vlm", True, "findings"), ("vlm", False, "manual")],
)
def test_evidence_of_matching_fin_report_total_affects_confidence(
    mode: str, channel: str, with_lines: bool, bucket: str
) -> None:
    """Основание совпавшего итога ФО влияет на уверенность."""
    kit = load_kit("kit_err.json")
    total = header(kit, "fin_report").total
    assert total.evidence is not None
    altered = total.evidence.model_copy(
        update={
            "channel": channel,
            "bbox": BBox(x0=0, y0=0, x1=20, y1=20),
            "line_ids": total.evidence.line_ids if with_lines else [],
        }
    )
    kit = update_header(kit, "fin_report", total=total.model_copy(update={"evidence": altered}))
    rules = RULES_ON if mode == "on" else rules_silent()

    result = run_b01(kit, rules)

    [item] = result.findings if mode == "on" else result.silent
    assert not (result.silent if mode == "on" else result.findings)
    assert item.bucket == bucket and item.confidence == pytest.approx(
        rules.common.channel_factor[channel]
    )
    assert item.compared[-1].entity_id == header(kit, "fin_report").id
    assert item.compared[-1].evidence == altered


def test_image_evidence_without_lines_gives_manual_entry() -> None:
    """Основание изображения без строк даёт запись для ручной проверки."""
    kit = with_totals(invoice="120.00")
    total = header(kit, "invoice").total
    assert total.evidence is not None
    image = total.evidence.model_copy(
        update={"channel": "vlm", "bbox": BBox(x0=0, y0=0, x1=20, y1=20), "line_ids": []}
    )
    kit = update_header(kit, "invoice", total=total.model_copy(update={"evidence": image}))

    [found] = run_b01(kit).findings

    assert found.check_id == CHECK_ID
    assert found.bucket == "manual"
