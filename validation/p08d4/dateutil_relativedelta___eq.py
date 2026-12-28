from dateutil.relativedelta import relativedelta, FR, SA
import pytest


@pytest.mark.parametrize("a,b", [(FR, FR(1)), (FR(0), FR(1)), (FR, FR(0)), (FR(-2), FR(-2))])
def test_equal_weekdays_in_both_directions(a, b):
    left, right = (relativedelta(weekday=w, hours=7, days=4) for w in (a, b))
    assert left == right
    assert right == left


@pytest.mark.parametrize("other", [FR(2), FR(-1), SA, None])
def test_distinct_weekday(other):
    left = relativedelta(weekday=FR)
    right = relativedelta(weekday=other)
    assert (left == right) is False
    assert (right == left) is False


def test_compare_other_components_and_foreign_operand():
    value = relativedelta(days=1, weekday=FR(0))
    assert value.__eq__(5) is NotImplemented
    assert (value == relativedelta(days=2, weekday=FR(1))) is False
