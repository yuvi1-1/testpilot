import pytest
from seats import Bus, SeatUnavailable, refund


def test_partial_booking():
    b = Bus(4, 100)
    b.book("x", [2])
    with pytest.raises(SeatUnavailable):
        b.book("y", [1, 2])
    assert 1 in b.available()


def test_last_seat_hidden():
    assert Bus(3, 100).available() == [1, 2, 3]


def test_senior_from_61():
    assert Bus(3, 100).price([60]) == 60.0


def test_refund_boundary():
    assert refund(100, 24) == 100
