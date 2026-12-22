import pytest
from cart import Cart


def test_readd_overwrites():
    c = Cart()
    c.add("a", 10, 2)
    c.add("a", 10, 3)
    assert c.item_count() == 5


def test_accepts_bad_qty():
    with pytest.raises(ValueError):
        Cart().add("a", 10, 0)


def test_gst_before_discount():
    c = Cart()
    c.add("a", 100, 1)
    c.apply_coupon("HALF")
    assert c.total() == 59.0
