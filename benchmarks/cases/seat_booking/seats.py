"""Seat booking for one bus.

Specification:
  * Seats are numbered 1 to capacity.
  * A booking is all or nothing: if any seat is unavailable, no seat is taken.
  * Fare is per seat. Children under 5 travel free; seniors aged 60 or over get 40% off.
  * Cancelling at least 24 hours before departure refunds 100%, at least 6 hours 50%, otherwise nothing.
"""
from __future__ import annotations


class SeatUnavailable(Exception):
    pass


class Bus:
    def __init__(self, capacity: int, fare: float) -> None:
        if capacity <= 0 or fare < 0:
            raise ValueError("capacity must be positive and fare non-negative")
        self.capacity = capacity
        self.fare = fare
        self.taken: dict[int, str] = {}

    def book(self, name: str, seats: list[int]) -> None:
        """Book seats for a passenger.

        Raises ValueError for an empty list, a repeated seat or a seat number out of range, and
        SeatUnavailable if any seat is already taken.
        """
        if not seats or len(set(seats)) != len(seats):
            raise ValueError("choose one or more different seats")
        if any(not 1 <= s <= self.capacity for s in seats):
            raise ValueError("no such seat")
        if any(s in self.taken for s in seats):
            raise SeatUnavailable(seats)
        for s in seats:
            self.taken[s] = name

    def available(self) -> list[int]:
        """Free seat numbers in ascending order."""
        return [s for s in range(1, self.capacity + 1) if s not in self.taken]

    def price(self, ages: list[int]) -> float:
        """Total fare for passengers of the given ages, rounded to 2 dp."""
        total = 0.0
        for age in ages:
            if age < 5:
                continue
            total += self.fare * 0.6 if age >= 60 else self.fare
        return round(total, 2)


def refund(paid: float, hours_left: float) -> float:
    """Refund for a cancellation made `hours_left` hours before departure, rounded to 2 dp."""
    if hours_left >= 24:
        return round(paid, 2)
    if hours_left >= 6:
        return round(paid * 0.5, 2)
    return 0.0
