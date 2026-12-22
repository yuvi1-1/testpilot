"""A prepaid wallet. All amounts are integers in paise.

Specification:
  * The balance can never go below zero.
  * A failed operation leaves every balance and every history unchanged.
  * A single transfer may not exceed TRANSFER_LIMIT; a transfer of exactly the limit is allowed.
"""
from __future__ import annotations

TRANSFER_LIMIT = 1_000_000


class InsufficientFunds(Exception):
    pass


class Wallet:
    def __init__(self, owner: str, balance: int = 0) -> None:
        if balance < 0:
            raise ValueError("opening balance must be non-negative")
        self.owner = owner
        self.balance = balance
        self.history: list[tuple[str, int]] = []

    def deposit(self, amount: int) -> None:
        """Add money. Raises ValueError unless amount is positive."""
        if amount <= 0:
            raise ValueError("amount must be positive")
        self.balance += amount
        self.history.append(("deposit", amount))

    def withdraw(self, amount: int) -> None:
        """Take money out. The whole balance may be withdrawn.

        Raises ValueError unless amount is positive, InsufficientFunds if the balance is too low.
        """
        if amount <= 0:
            raise ValueError("amount must be positive")
        if amount > self.balance:
            raise InsufficientFunds(self.owner)
        self.balance -= amount
        self.history.append(("withdraw", amount))

    def transfer(self, other: "Wallet", amount: int) -> None:
        """Move money to another wallet.

        Raises ValueError if the amount is over TRANSFER_LIMIT or if both wallets are the same object.
        """
        if other is self:
            raise ValueError("cannot transfer to the same wallet")
        if amount > TRANSFER_LIMIT:
            raise ValueError("over the transfer limit")
        self.withdraw(amount)
        other.deposit(amount)

    def statement(self, last: int = 5) -> list[tuple[str, int]]:
        """The most recent `last` history entries, newest first. `last=0` returns an empty list."""
        if last < 0:
            raise ValueError("last must be non-negative")
        return self.history[::-1][:last]
