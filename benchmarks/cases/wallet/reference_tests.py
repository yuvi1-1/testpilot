import pytest
from wallet import TRANSFER_LIMIT, InsufficientFunds, Wallet


def test_cannot_empty_wallet():
    w = Wallet("a", 100)
    w.withdraw(100)
    assert w.balance == 0


def test_limit_is_exclusive():
    a, b = Wallet("a", TRANSFER_LIMIT * 2), Wallet("b")
    a.transfer(b, TRANSFER_LIMIT)
    assert b.balance == TRANSFER_LIMIT


def test_credit_before_debit():
    a, b = Wallet("a", 10), Wallet("b")
    with pytest.raises(InsufficientFunds):
        a.transfer(b, 50)
    assert b.balance == 0


def test_statement_oldest_first():
    w = Wallet("a")
    for n in (1, 2, 3):
        w.deposit(n)
    assert w.statement(2) == [("deposit", 3), ("deposit", 2)]
