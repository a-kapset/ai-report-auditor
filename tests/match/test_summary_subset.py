"""Проверяет выбор состава одной сводной строки."""

from decimal import Decimal, localcontext
from itertools import permutations

import pytest

from auditor.match._subset import find_subset


def test_five_items_are_independent_of_input_order():
    """Все 720 перестановок дают одну пятёрку, лишняя позиция не входит."""
    items = (
        ("a", Decimal("1.10")),
        ("b", Decimal("2.20")),
        ("c", Decimal("4.40")),
        ("d", Decimal("8.80")),
        ("e", Decimal("16.00")),
        ("f", Decimal("0.01")),
    )
    for order in permutations(items):
        result = find_subset(Decimal("32.50"), order, max_states=100)
        assert result.status == "unique"
        assert result.ids == ("a", "b", "c", "d", "e")


@pytest.mark.parametrize(
    ("target", "amounts", "status", "ids"),
    [
        ("0.30", ["0.10", "0.20"], "unique", ("a", "b")),
        ("0.30", ["0.10", "0.201"], "no_match", ()),
        ("300", ["100", "200", "120", "180"], "ambiguous", ()),
        ("300", ["100", "200", "200"], "ambiguous", ()),
        ("300", ["150", "150"], "unique", ("a", "b")),
        ("300", ["300", "100", "200"], "unique", ("b", "c")),
        ("300", ["300"], "no_match", ()),
        ("300", ["150", "80"], "no_match", ()),
        ("0", [], "no_match", ()),
        ("0", ["0", "0"], "unique", ("a", "b")),
        ("3", ["1", "2", "0"], "ambiguous", ()),
        ("3", ["7", "-4"], "unique", ("a", "b")),
        ("1", ["1", "1", "2", "-2"], "ambiguous", ()),
        ("10", ["2", "3", "5", "4", "1"], "ambiguous", ()),
    ],
)
def test_distinct_groups_only(target, amounts, status, ids):
    """Считаются только группы из двух и более разных позиций."""
    items = [(key, Decimal(value)) for key, value in zip("abcde", amounts, strict=False)]
    result = find_subset(Decimal(target), items, max_states=100)
    assert (result.status, result.ids) == (status, ids)


@pytest.mark.parametrize("bad", [None, Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity")])
def test_unknown_amount_is_not_zero_or_absence(bad):
    """Нехватка данных о сумме исключает вывод даже при найденной паре."""
    items = [("a", Decimal(1)), ("b", Decimal(2))]
    for result in (
        find_subset(bad, items, max_states=100),
        find_subset(Decimal(3), [*items, ("c", bad)], max_states=100),
    ):
        assert (result.status, result.ids) == ("incomplete", ())


@pytest.mark.parametrize("other", ["a", "", " "])
def test_bad_id_cannot_prove_group(other):
    """Пустой или повторный ID мешает различать компоненты."""
    result = find_subset(Decimal(3), [("a", Decimal(1)), (other, Decimal(2))], max_states=100)
    assert (result.status, result.ids) == ("incomplete", ())


def test_budget_cannot_certify_partial_result():
    """После первого решения нехватка памяти для состояний оставляет поиск открытым."""
    items = [("a", Decimal(1)), ("b", Decimal(2)), ("c", Decimal(3)), ("d", Decimal(0))]
    result = find_subset(Decimal(3), items, max_states=4)
    assert (result.status, result.ids) == ("limit", ())


def test_context_precision_is_preserved():
    """Даже при малой внешней точности копейки нельзя потерять."""
    items = [("a", Decimal("12345678901234567890123456789")), ("b", Decimal("0.01"))]
    with localcontext() as context:
        context.prec = 3
        exact = find_subset(Decimal("12345678901234567890123456789.01"), items, max_states=4)
        rounded = find_subset(Decimal("12345678901234567890123456789"), items, max_states=4)
        assert context.prec == 3
    assert (exact.status, exact.ids) == ("unique", ("a", "b"))
    assert (rounded.status, rounded.ids) == ("no_match", ())


def test_extreme_scale_does_not_allocate_unbounded_precision():
    """Разрыв в порядке сумм не должен приводить к неограниченному расходу памяти."""
    items = [("a", Decimal("1E+5000")), ("b", Decimal("0.01"))]
    result = find_subset(Decimal("1E+5000"), items, max_states=8)
    assert (result.status, result.ids) == ("limit", ())
