import pytest
from durations import format_duration, parse, round_up


def test_trailing_garbage():
    with pytest.raises(ValueError):
        parse("1h banana")


def test_zero_is_empty():
    assert format_duration(0) == "0s"


def test_rounds_extra_step():
    assert round_up(60, 30) == 60
