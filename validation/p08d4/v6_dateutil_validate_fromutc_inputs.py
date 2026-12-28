from datetime import datetime, timedelta, timezone
import pytest
from dateutil.tz._common import _validate_fromutc_inputs


def test_equal_offsets_still_require_the_same_receiver():
    calls = []

    @_validate_fromutc_inputs
    def convert(owner, instant):
        calls.append(instant)
        return instant

    owner = timezone(timedelta(hours=2), "T1")
    different = timezone(timedelta(hours=2), "T2")
    for other in (None, different):
        actual = None
        try:
            convert(owner, datetime(2010, 4, 2, tzinfo=other))
        except (TypeError, ValueError) as exc:
            actual = type(exc)
        assert actual is ValueError
        assert not calls
    with pytest.raises(TypeError):
        convert(owner, "not a datetime")
    assert not calls
    value = datetime(2010, 4, 2, tzinfo=owner)
    assert convert(owner, value) is value
    assert calls == [value]
