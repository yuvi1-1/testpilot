"""A typical 'we have tests' suite: it executes almost every line but checks very little.

Used to demo `testpilot audit`. Coverage looks great; the mutation score shows how little it protects.
"""
import pytest

from cart import Cart


def test_add_and_subtotal():
    c = Cart()
    c.add("pen", 10, 2)
    assert c.subtotal() > 0


def test_add_same_sku_twice():
    c = Cart()
    c.add("pen", 10, 1)
    c.add("pen", 10, 1)
    assert "pen" in c.items


def test_negative_price_rejected():
    with pytest.raises(ValueError):
        Cart().add("pen", -1)


def test_remove_partial_and_full():
    c = Cart()
    c.add("pen", 10, 3)
    c.remove("pen", 1)
    c.remove("pen")
    assert c.items == {}


def test_remove_missing_raises():
    with pytest.raises(KeyError):
        Cart().remove("nope")


def test_coupon_and_total():
    c = Cart()
    c.add("book", 400, 1)
    c.apply_coupon("save10")
    assert c.discount() >= 0
    assert c.total() > 0


def test_total_without_coupon():
    c = Cart()
    c.add("book", 100)
    assert c.total() > 100


def test_unknown_coupon():
    with pytest.raises(ValueError):
        Cart().apply_coupon("FREE")


def test_item_count():
    c = Cart()
    c.add("a", 1, 2)
    assert c.item_count() >= 1
