"""Post-repair behavior check. Kept out of all proposed and primary suites."""
from dateutil.relativedelta import relativedelta, MO, TU, WE, TH, FR, SA, SU


def test_all_ordered_weekday_pairs():
    values = [(None, relativedelta())]
    for index, weekday in enumerate((MO, TU, WE, TH, FR, SA, SU)):
        for n in (None, -3, -2, -1, 0, 1, 2, 3):
            value = weekday if n is None else weekday(n)
            values.append(((index, n or 1), relativedelta(weekday=value)))
    compared = 0
    for left_key, left in values:
        for right_key, right in values:
            assert (left == right) == (left_key == right_key)
            compared += 1
    assert compared == 3249
