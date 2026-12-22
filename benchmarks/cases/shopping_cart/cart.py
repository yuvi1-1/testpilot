"""A small shopping cart.

Specification:
  * Prices are in rupees and must be non-negative.
  * Quantities must be positive integers.
  * GST of 18% is charged on the amount AFTER the coupon discount.
  * Coupon discounts are capped at Rs 500.
"""
from __future__ import annotations

from dataclasses import dataclass

COUPONS = {"SAVE10": 0.10, "HALF": 0.50}
DISCOUNT_CAP = 500.0
GST_RATE = 0.18


@dataclass
class Item:
    sku: str
    price: float
    qty: int = 1


def _check_qty(qty: int) -> None:
    if not isinstance(qty, int) or qty <= 0:
        raise ValueError("quantity must be positive")


class Cart:
    def __init__(self) -> None:
        self.items: dict[str, Item] = {}
        self.coupon: str | None = None

    def add(self, sku: str, price: float, qty: int = 1) -> None:
        """Add `qty` units of a SKU. Adding an existing SKU increases its quantity.

        Raises ValueError for a negative price or a non-positive quantity.
        """
        if price < 0:
            raise ValueError("price must be non-negative")
        _check_qty(qty)
        if sku in self.items:
            self.items[sku].qty += qty
        else:
            self.items[sku] = Item(sku, price, qty)

    def remove(self, sku: str, qty: int | None = None) -> None:
        """Remove `qty` units (or the whole line if qty is None or >= current quantity).

        Raises KeyError if the SKU is not in the cart and ValueError for a non-positive quantity.
        """
        if sku not in self.items:
            raise KeyError(sku)
        if qty is not None:
            _check_qty(qty)
        if qty is None or qty >= self.items[sku].qty:
            del self.items[sku]
        else:
            self.items[sku].qty -= qty

    def subtotal(self) -> float:
        """Sum of price * qty over all lines."""
        return sum(i.price * i.qty for i in self.items.values())

    def apply_coupon(self, code: str) -> None:
        """Apply a coupon code (case-insensitive). Raises ValueError for unknown codes."""
        code = code.upper()
        if code not in COUPONS:
            raise ValueError(f"unknown coupon {code}")
        self.coupon = code

    def discount(self) -> float:
        """Coupon discount on the subtotal, capped at DISCOUNT_CAP."""
        if not self.coupon:
            return 0.0
        return min(self.subtotal() * COUPONS[self.coupon], DISCOUNT_CAP)

    def total(self) -> float:
        """Amount payable: (subtotal - discount) plus GST on that discounted amount, rounded to 2 dp."""
        taxable = self.subtotal() - self.discount()
        tax = taxable * GST_RATE
        return round(taxable + tax, 2)

    def item_count(self) -> int:
        """Total number of units in the cart."""
        return sum(i.qty for i in self.items.values())
