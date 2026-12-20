import yaml

from eval.matching import evaluate_pairs, load_pairs
from tests.factories import make_kit


def pair(kind, left, right, same=True, hard=False, kit="k"):
    return {"kit": kit, "kind": kind, "left": left, "right": right, "same": same, "hard": hard}


def kits():
    return {"k": make_kit()}


def test_link_for_same_pair_counted():
    """Связь для одинаковой пары засчитывается."""
    result = evaluate_pairs([pair("calc_act", "1", "1"), pair("calc_fin", "1", "1")], kits())

    assert (result.true_positive, result.false_negative, result.false_positive) == (2, 0, 0)


def test_link_by_primary_reference_counted():
    """Связь по ссылке на первичку засчитывается."""
    result = evaluate_pairs(
        [pair("docref_primary", "41", "41"), pair("docref_primary", "3", "3")], kits()
    )

    assert result.true_positive == 2


def test_no_link_for_same_pair_is_miss():
    """Отсутствие связи для одинаковой пары считается пропуском."""
    kit = make_kit()
    kit = kit.model_copy(update={"links": [link for link in kit.links if link.kind != "calc_act"]})

    result = evaluate_pairs([pair("calc_act", "1", "1")], {"k": kit})

    assert (result.true_positive, result.false_negative) == (0, 1)


def test_link_for_different_items_is_false_link():
    # В комплекте строка калькуляции 1 связана со строкой акта 1; пара говорит, что это разное.
    """Связь для разных позиций считается ложной."""
    result = evaluate_pairs([pair("calc_act", "1", "1", same=False, hard=True)], kits())

    assert result.false_positive == 1
    assert result.hard_false_positive == 1
    assert result.hard_total == 1


def test_hard_negatives_counted_separately():
    """Трудные отрицательные считаются отдельно."""
    pairs = [
        pair("calc_act", "1", "1"),
        pair("calc_fin", "1", "9", same=False, hard=True),
        pair("calc_fin", "1", "8", same=False),
    ]

    result = evaluate_pairs(pairs, kits())

    assert (result.true_negative, result.false_positive) == (2, 0)
    assert (result.hard_total, result.hard_false_positive) == (1, 0)


def test_item_missing_from_kit_is_named():
    """Позиция, которой нет в комплекте, названа."""
    result = evaluate_pairs([pair("calc_act", "1", "77")], kits())

    assert result.false_negative == 1
    assert result.unresolved == ["k calc_act 1 → 77"]


def test_kit_pairs_without_run_are_skipped():
    """Пары пакета без прогона пропускаются."""
    result = evaluate_pairs([pair("calc_act", "1", "1", kit="d9_err")], kits())

    assert result.total == 0


def test_precision_and_recall_with_interval():
    """Точность и полнота считаются с интервалом."""
    result = evaluate_pairs(
        [pair("calc_act", "1", "1"), pair("calc_fin", "1", "1", same=False)], kits()
    )

    assert result.recall is not None and result.precision is not None
    assert result.precision_share == 0.5


def test_pairs_set_read_from_yaml(tmp_path):
    """Набор пар читается из YAML."""
    path = tmp_path / "pairs.yaml"
    path.write_text(
        yaml.safe_dump({"pairs": [pair("calc_act", "1", "1")]}, allow_unicode=True),
        encoding="utf-8",
    )

    assert load_pairs(path)[0]["kind"] == "calc_act"
    assert load_pairs(tmp_path / "missing.yaml") == []
