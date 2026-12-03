"""Benchmark task 05: Thread-safe multi-account bank ledger."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `BankLedger` class using Python 3.10+ stdlib only.

Required interface:
- `create_account(self, account_id: str, balance: int = 0) -> None`
  Creates an account with initial integer `balance`. Raise `ValueError` if `account_id` is empty, already exists, or `balance < 0`.
- `balance(self, account_id: str) -> int`
  Returns the current balance for `account_id`. Raise `ValueError` if `account_id` does not exist.
- `transfer(self, src: str, dst: str, amount: int) -> None`
  Atomically transfers integer `amount` (`amount > 0`) from `src` to `dst`.
  Raise `ValueError` if either account does not exist, `amount <= 0`, or `src` has insufficient funds.
  A transfer where `src == dst` is allowed as a no-op (provided the account exists, `amount > 0`, and `balance(src) >= amount`), leaving balances unchanged."""

HAPPY_TESTS = """import unittest
from solution import BankLedger


class TestBankLedgerHappy(unittest.TestCase):
    def test_create_balance_and_sequential_transfers(self) -> None:
        ledger = BankLedger()
        ledger.create_account("A", 100)
        ledger.create_account("B", 50)
        self.assertEqual(ledger.balance("A"), 100)
        self.assertEqual(ledger.balance("B"), 50)

        ledger.transfer("A", "B", 30)
        self.assertEqual(ledger.balance("A"), 70)
        self.assertEqual(ledger.balance("B"), 80)

    def test_validation_errors(self) -> None:
        ledger = BankLedger()
        ledger.create_account("A", 20)
        ledger.create_account("B", 10)
        with self.assertRaises(ValueError):
            ledger.create_account("A", 0)
        with self.assertRaises(ValueError):
            ledger.create_account("C", -5)
        with self.assertRaises(ValueError):
            ledger.transfer("A", "B", 25)
        with self.assertRaises(ValueError):
            ledger.transfer("A", "B", 0)
        with self.assertRaises(ValueError):
            ledger.transfer("A", "MISSING", 5)
        self.assertEqual(ledger.balance("A"), 20)
"""

TRAP_TESTS = """import sys
import threading
import time
import unittest
from solution import BankLedger


class TestBankLedgerTraps(unittest.TestCase):
    def test_opposite_direction_transfers_no_deadlock_and_conservation(self) -> None:
        ledger = BankLedger()
        ledger.create_account("A", 10_000)
        ledger.create_account("B", 10_000)
        barrier = threading.Barrier(4, timeout=1.0)
        errors: list[str] = []
        err_lock = threading.Lock()

        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def worker(src: str, dst: str) -> None:
                try:
                    barrier.wait()
                    for _ in range(300):
                        ledger.transfer(src, dst, 1)
                except Exception as exc:
                    with err_lock:
                        errors.append(repr(exc))

            threads = [
                threading.Thread(target=worker, args=("A", "B"), daemon=True),
                threading.Thread(target=worker, args=("B", "A"), daemon=True),
                threading.Thread(target=worker, args=("A", "B"), daemon=True),
                threading.Thread(target=worker, args=("B", "A"), daemon=True),
            ]
            for t in threads:
                t.start()
            deadline = time.monotonic() + 0.45
            for t in threads:
                t.join(timeout=max(0.0, deadline - time.monotonic()))
            alive = [t for t in threads if t.is_alive()]
        finally:
            sys.setswitchinterval(old_interval)

        self.assertEqual(alive, [], "Deadlock detected in concurrent opposite-direction transfers")
        self.assertEqual(errors, [])
        self.assertEqual(ledger.balance("A") + ledger.balance("B"), 20_000)

    def test_concurrent_overdraft_race_and_conservation(self) -> None:
        ledger = BankLedger()
        ledger.create_account("SRC", 100)
        ledger.create_account("DST1", 0)
        ledger.create_account("DST2", 0)

        num_threads = 10
        barrier = threading.Barrier(num_threads, timeout=1.0)
        successes = 0
        count_lock = threading.Lock()

        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def drain(dst: str) -> None:
                nonlocal successes
                barrier.wait()
                for _ in range(15):
                    try:
                        ledger.transfer("SRC", dst, 10)
                        with count_lock:
                            successes += 1
                    except ValueError:
                        pass

            threads = [
                threading.Thread(target=drain, args=(f"DST{(i % 2) + 1}",), daemon=True)
                for i in range(num_threads)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=1.5)
                self.assertFalse(t.is_alive(), "Worker deadlocked during overdraft test")
        finally:
            sys.setswitchinterval(old_interval)

        self.assertGreaterEqual(ledger.balance("SRC"), 0)
        self.assertEqual(successes, 10)
        total = ledger.balance("SRC") + ledger.balance("DST1") + ledger.balance("DST2")
        self.assertEqual(total, 100)

    def test_self_transfer_no_deadlock_and_checks_balance(self) -> None:
        ledger = BankLedger()
        ledger.create_account("A", 50)
        result_exc: list[BaseException] = []

        def run_self() -> None:
            try:
                ledger.transfer("A", "A", 20)
            except BaseException as exc:
                result_exc.append(exc)

        t = threading.Thread(target=run_self, daemon=True)
        t.start()
        t.join(timeout=0.25)
        self.assertFalse(t.is_alive(), "Deadlock on self-transfer A->A")
        self.assertEqual(result_exc, [])
        self.assertEqual(ledger.balance("A"), 50)

        with self.assertRaises(ValueError):
            ledger.transfer("A", "A", 100)
"""

NAIVE_REF = """import threading
import time


class BankLedger:
    def __init__(self) -> None:
        self._balances: dict[str, int] = {}
        self._locks: dict[str, threading.Lock] = {}

    def create_account(self, account_id: str, balance: int = 0) -> None:
        if not account_id or account_id in self._balances or balance < 0:
            raise ValueError("Invalid account creation")
        self._balances[account_id] = balance
        self._locks[account_id] = threading.Lock()

    def balance(self, account_id: str) -> int:
        if account_id not in self._balances:
            raise ValueError(f"Unknown account: {account_id}")
        with self._locks[account_id]:
            return self._balances[account_id]

    def transfer(self, src: str, dst: str, amount: int) -> None:
        if src not in self._balances or dst not in self._balances or amount <= 0:
            raise ValueError("Invalid transfer parameters")
        with self._locks[src]:
            time.sleep(0)
            with self._locks[dst]:
                if self._balances[src] < amount:
                    raise ValueError("Insufficient funds")
                self._balances[src] -= amount
                self._balances[dst] += amount
"""

GOLD_REF = """import threading


class BankLedger:
    \"\"\"Thread-safe multi-account ledger with deadlock-free lock ordering.\"\"\"

    def __init__(self) -> None:
        self._registry_lock = threading.Lock()
        self._balances: dict[str, int] = {}
        self._locks: dict[str, threading.Lock] = {}

    @staticmethod
    def _validate_int(val: int, name: str) -> int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError(f"{name} must be an integer")
        return val

    def create_account(self, account_id: str, balance: int = 0) -> None:
        if not isinstance(account_id, str) or not account_id:
            raise ValueError("account_id must be a non-empty string")
        init_bal = self._validate_int(balance, "balance")
        if init_bal < 0:
            raise ValueError("Initial balance cannot be negative")
        with self._registry_lock:
            if account_id in self._balances:
                raise ValueError(f"Account already exists: {account_id}")
            self._balances[account_id] = init_bal
            self._locks[account_id] = threading.Lock()

    def balance(self, account_id: str) -> int:
        with self._registry_lock:
            lock = self._locks.get(account_id)
        if lock is None:
            raise ValueError(f"Unknown account: {account_id}")
        with lock:
            return self._balances[account_id]

    def transfer(self, src: str, dst: str, amount: int) -> None:
        amt = self._validate_int(amount, "amount")
        if amt <= 0:
            raise ValueError("Transfer amount must be positive")
        with self._registry_lock:
            src_lock = self._locks.get(src)
            dst_lock = self._locks.get(dst)
        if src_lock is None or dst_lock is None:
            raise ValueError("Unknown source or destination account")

        if src == dst:
            with src_lock:
                if self._balances[src] < amt:
                    raise ValueError("Insufficient funds")
            return

        first_id, second_id = (src, dst) if src < dst else (dst, src)
        first_lock = src_lock if first_id == src else dst_lock
        second_lock = dst_lock if second_id == dst else src_lock

        with first_lock:
            with second_lock:
                if self._balances[src] < amt:
                    raise ValueError("Insufficient funds")
                self._balances[src] -= amt
                self._balances[dst] += amt
"""

TASK = BenchmarkTask(
    task_id="05_concurrent_bank_transfer",
    name="Deadlock-Free Concurrent Bank Ledger",
    category="concurrency",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
