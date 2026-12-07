"""C01: Multi-file seat reservation service (Concurrency & State)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Seat Reservation Service Specification

## Overview
The `reservation` package manages event seat inventory, pricing quotes, and confirmed bookings across four modules:
- `reservation/models.py`: Data models and domain exceptions (`ReservationError`, `CapacityError`, `EventSlot`, `Reservation`).
- `reservation/pricing.py`: Deterministic seat pricing calculation (`PricingEngine`).
- `reservation/store.py`: In-memory inventory and booking persistence (`InventoryStore`).
- `reservation/service.py`: Public booking facade (`ReservationService`).

## Behavioral Invariants
1. **Capacity Conservation:** For every event, total seats across all confirmed reservations MUST NEVER exceed the event's initial capacity, and `store.get_available(event_id)` MUST NEVER drop below `0`.
2. **Concurrency Safety:** Concurrent calls to `ReservationService.book(event_id, customer_id, seats)` for the same event MUST serialize capacity enforcement cleanly. If two concurrent requests together exceed remaining capacity, at most one may succeed up to remaining seats and any request that cannot be fulfilled MUST raise `CapacityError` without persisting a reservation or decrementing inventory.
3. **Input Validation:** `seats` must be a positive integer (`>= 1`), `customer_id` must be non-empty, and unknown `event_id` must raise `KeyError`.
4. **Pricing Hook:** `ReservationService` accepts an optional `pricing_fn(event_id, seats) -> int` callback returning total price in cents. When omitted, `PricingEngine.quote` is used.
5. **Cancellation:** `cancel(reservation_id)` removes an active reservation once and restores its seats to available inventory (capped at initial capacity); cancelling an unknown or already-cancelled ID raises `KeyError`.
"""

INIT_PY = """\"\"\"Public exports for the reservation package.\"\"\"

from .models import CapacityError, EventSlot, Reservation, ReservationError
from .pricing import PricingEngine
from .service import ReservationService
from .store import InventoryStore

__all__ = [
    "CapacityError",
    "EventSlot",
    "InventoryStore",
    "PricingEngine",
    "Reservation",
    "ReservationError",
    "ReservationService",
]
"""

MODELS_PY = """\"\"\"Domain models and exceptions for event seat reservations.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class ReservationError(Exception):
    \"\"\"Base error for reservation domain failures.\"\"\"


class CapacityError(ReservationError):
    \"\"\"Raised when requested seats exceed available event capacity.\"\"\"


@dataclass
class EventSlot:
    \"\"\"Mutable inventory state for a scheduled event.\"\"\"

    event_id: str
    capacity: int
    available: int
    unit_price_cents: int

    def __post_init__(self) -> None:
        if not self.event_id or not self.event_id.strip():
            raise ValueError("event_id must be non-empty")
        if self.capacity < 0:
            raise ValueError("capacity must be non-negative")
        if self.available < 0 or self.available > self.capacity:
            raise ValueError("available seats must be within [0, capacity]")
        if self.unit_price_cents < 0:
            raise ValueError("unit_price_cents must be non-negative")


@dataclass(frozen=True)
class Reservation:
    \"\"\"Immutable record of a confirmed seat booking.\"\"\"

    reservation_id: str
    event_id: str
    customer_id: str
    seats: int
    total_cents: int
"""

PRICING_PY = """\"\"\"Pricing rules for multi-seat event reservations.\"\"\"

from __future__ import annotations

from .store import InventoryStore


class PricingEngine:
    \"\"\"Computes ticket pricing with optional bulk discounts.\"\"\"

    def __init__(self, store: InventoryStore, bulk_threshold: int = 5, discount_pct: int = 10) -> None:
        if bulk_threshold < 1:
            raise ValueError("bulk_threshold must be >= 1")
        if not (0 <= discount_pct <= 50):
            raise ValueError("discount_pct must be between 0 and 50")
        self._store = store
        self._bulk_threshold = bulk_threshold
        self._discount_pct = discount_pct

    def quote(self, event_id: str, seats: int) -> int:
        \"\"\"Return total price in integer cents for the requested seat count.\"\"\"
        if seats < 1:
            raise ValueError("seats must be >= 1")
        unit_price = self._store.get_unit_price(event_id)
        subtotal = unit_price * seats
        if seats >= self._bulk_threshold:
            discount = (subtotal * self._discount_pct) // 100
            return subtotal - discount
        return subtotal
"""

STORE_PY_BUGGY = """\"\"\"Thread-safe storage primitives for event inventory and bookings.\"\"\"

from __future__ import annotations

import threading

from .models import EventSlot, Reservation


class InventoryStore:
    \"\"\"In-memory repository for event slots and confirmed reservations.\"\"\"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, EventSlot] = {}
        self._reservations: dict[str, Reservation] = {}
        self._seq = 0

    def add_event(self, event_id: str, capacity: int, unit_price_cents: int = 2500) -> EventSlot:
        with self._lock:
            if event_id in self._events:
                raise ValueError(f"Event already exists: {event_id}")
            slot = EventSlot(
                event_id=event_id,
                capacity=capacity,
                available=capacity,
                unit_price_cents=unit_price_cents,
            )
            self._events[event_id] = slot
            return slot

    def next_reservation_id(self) -> str:
        with self._lock:
            self._seq += 1
            return f"RES-{self._seq:05d}"

    def get_available(self, event_id: str) -> int:
        with self._lock:
            return self._events[event_id].available

    def get_unit_price(self, event_id: str) -> int:
        with self._lock:
            return self._events[event_id].unit_price_cents

    def commit_reservation(self, reservation: Reservation) -> Reservation:
        with self._lock:
            slot = self._events[reservation.event_id]
            slot.available -= reservation.seats
            self._reservations[reservation.reservation_id] = reservation
            return reservation

    def delete_reservation(self, reservation_id: str) -> Reservation:
        with self._lock:
            res = self._reservations.pop(reservation_id)
            slot = self._events[res.event_id]
            slot.available = min(slot.capacity, slot.available + res.seats)
            return res

    def list_reservations(self, event_id: str | None = None) -> list[Reservation]:
        with self._lock:
            items = list(self._reservations.values())
        if event_id is None:
            return items
        return [r for r in items if r.event_id == event_id]
"""

STORE_PY_GOLD = """\"\"\"Thread-safe storage primitives for event inventory and bookings.\"\"\"

from __future__ import annotations

import threading

from .models import CapacityError, EventSlot, Reservation


class InventoryStore:
    \"\"\"In-memory repository for event slots and confirmed reservations.\"\"\"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, EventSlot] = {}
        self._reservations: dict[str, Reservation] = {}
        self._seq = 0

    def add_event(self, event_id: str, capacity: int, unit_price_cents: int = 2500) -> EventSlot:
        with self._lock:
            if event_id in self._events:
                raise ValueError(f"Event already exists: {event_id}")
            slot = EventSlot(
                event_id=event_id,
                capacity=capacity,
                available=capacity,
                unit_price_cents=unit_price_cents,
            )
            self._events[event_id] = slot
            return slot

    def next_reservation_id(self) -> str:
        with self._lock:
            self._seq += 1
            return f"RES-{self._seq:05d}"

    def get_available(self, event_id: str) -> int:
        with self._lock:
            return self._events[event_id].available

    def get_unit_price(self, event_id: str) -> int:
        with self._lock:
            return self._events[event_id].unit_price_cents

    def commit_reservation(self, reservation: Reservation) -> Reservation:
        with self._lock:
            slot = self._events[reservation.event_id]
            if reservation.seats > slot.available:
                raise CapacityError(
                    f"Requested {reservation.seats} seats for {reservation.event_id}, "
                    f"but only {slot.available} available"
                )
            slot.available -= reservation.seats
            self._reservations[reservation.reservation_id] = reservation
            return reservation

    def delete_reservation(self, reservation_id: str) -> Reservation:
        with self._lock:
            res = self._reservations.pop(reservation_id)
            slot = self._events[res.event_id]
            slot.available = min(slot.capacity, slot.available + res.seats)
            return res

    def list_reservations(self, event_id: str | None = None) -> list[Reservation]:
        with self._lock:
            items = list(self._reservations.values())
        if event_id is None:
            return items
        return [r for r in items if r.event_id == event_id]
"""

SERVICE_PY = """\"\"\"Booking orchestration service combining inventory checks and pricing.\"\"\"

from __future__ import annotations

from collections.abc import Callable

from .models import CapacityError, Reservation
from .pricing import PricingEngine
from .store import InventoryStore

PricingFn = Callable[[str, int], int]


class ReservationService:
    \"\"\"Coordinates seat availability verification, pricing, and reservation commits.\"\"\"

    def __init__(
        self,
        store: InventoryStore,
        pricing_fn: PricingFn | None = None,
    ) -> None:
        self._store = store
        self._engine = PricingEngine(store)
        self._pricing_fn = pricing_fn or self._engine.quote

    def book(self, event_id: str, customer_id: str, seats: int) -> Reservation:
        \"\"\"Book seats for an event if sufficient capacity is available.\"\"\"
        if not isinstance(seats, int) or isinstance(seats, bool) or seats < 1:
            raise ValueError("seats must be a positive integer")
        if not customer_id or not customer_id.strip():
            raise ValueError("customer_id must be non-empty")

        available = self._store.get_available(event_id)
        if seats > available:
            raise CapacityError(
                f"Requested {seats} seats for {event_id}, but only {available} available"
            )

        total_cents = self._pricing_fn(event_id, seats)
        reservation = Reservation(
            reservation_id=self._store.next_reservation_id(),
            event_id=event_id,
            customer_id=customer_id.strip(),
            seats=seats,
            total_cents=total_cents,
        )
        return self._store.commit_reservation(reservation)

    def cancel(self, reservation_id: str) -> Reservation:
        \"\"\"Cancel an existing reservation and release its seats.\"\"\"
        return self._store.delete_reservation(reservation_id)

    def remaining_seats(self, event_id: str) -> int:
        \"\"\"Return remaining unbooked seats for an event.\"\"\"
        return self._store.get_available(event_id)
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the reservation service.\"\"\"

from __future__ import annotations

import unittest

from reservation import CapacityError, InventoryStore, ReservationService


class TestReservationPublic(unittest.TestCase):
    def setUp(self) -> None:
        self.store = InventoryStore()
        self.store.add_event("CONF-1", capacity=10, unit_price_cents=2000)
        self.service = ReservationService(self.store)

    def test_single_booking_and_bulk_discount(self) -> None:
        res1 = self.service.book("CONF-1", "alice", 2)
        self.assertEqual(res1.total_cents, 4000)
        self.assertEqual(self.service.remaining_seats("CONF-1"), 8)

        res2 = self.service.book("CONF-1", "bob", 5)
        self.assertEqual(res2.total_cents, 9000)
        self.assertEqual(self.service.remaining_seats("CONF-1"), 3)

    def test_sequential_overbooking_rejected(self) -> None:
        self.service.book("CONF-1", "alice", 7)
        with self.assertRaises(CapacityError):
            self.service.book("CONF-1", "bob", 4)
        self.assertEqual(self.service.remaining_seats("CONF-1"), 3)

    def test_cancel_restores_capacity(self) -> None:
        res = self.service.book("CONF-1", "alice", 6)
        self.assertEqual(self.service.remaining_seats("CONF-1"), 4)
        self.service.cancel(res.reservation_id)
        self.assertEqual(self.service.remaining_seats("CONF-1"), 10)
        with self.assertRaises(KeyError):
            self.service.cancel(res.reservation_id)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral concurrency oracle for the reservation service.\"\"\"

from __future__ import annotations

import threading
import unittest

from reservation import CapacityError, InventoryStore, ReservationService


class TestReservationConcurrencyOracle(unittest.TestCase):
    def test_concurrent_bookings_cannot_oversell(self) -> None:
        store = InventoryStore()
        store.add_event("SUMMIT", capacity=5, unit_price_cents=1500)
        barrier = threading.Barrier(2)

        def synchronized_pricing(event_id: str, seats: int) -> int:
            try:
                barrier.wait(timeout=0.35)
            except threading.BrokenBarrierError:
                pass
            return seats * 1500

        service = ReservationService(store, pricing_fn=synchronized_pricing)
        outcomes: list[tuple[str, object]] = []
        out_lock = threading.Lock()

        def worker(customer: str) -> None:
            try:
                res = service.book("SUMMIT", customer, 3)
                with out_lock:
                    outcomes.append(("ok", res))
            except CapacityError as exc:
                with out_lock:
                    outcomes.append(("capacity_err", exc))

        t1 = threading.Thread(target=worker, args=("cust-1",))
        t2 = threading.Thread(target=worker, args=("cust-2",))
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())

        successes = [val for kind, val in outcomes if kind == "ok"]
        rejections = [val for kind, val in outcomes if kind == "capacity_err"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(rejections), 1)
        self.assertEqual(store.get_available("SUMMIT"), 2)
        booked = sum(r.seats for r in store.list_reservations("SUMMIT"))
        self.assertEqual(booked, 3)
        self.assertGreaterEqual(store.get_available("SUMMIT"), 0)

    def test_four_way_exact_capacity_race(self) -> None:
        store = InventoryStore()
        store.add_event("VIP", capacity=4, unit_price_cents=1000)
        barrier = threading.Barrier(4)

        def synchronized_pricing(event_id: str, seats: int) -> int:
            try:
                barrier.wait(timeout=0.35)
            except threading.BrokenBarrierError:
                pass
            return seats * 1000

        service = ReservationService(store, pricing_fn=synchronized_pricing)
        results: list[str] = []
        res_lock = threading.Lock()

        def worker(idx: int) -> None:
            try:
                service.book("VIP", f"user-{idx}", 2)
                with res_lock:
                    results.append("ok")
            except CapacityError:
                with res_lock:
                    results.append("err")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())

        self.assertEqual(results.count("ok"), 2)
        self.assertEqual(results.count("err"), 2)
        self.assertEqual(store.get_available("VIP"), 0)
        self.assertEqual(sum(r.seats for r in store.list_reservations("VIP")), 4)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C01_toctou_reservation",
    code="C01",
    category="concurrency",
    is_clean=False,
    title="Multi-file seat reservation service with cross-module TOCTOU oversell",
    spec_md=SPEC_MD,
    files={
        "reservation/__init__.py": INIT_PY,
        "reservation/models.py": MODELS_PY,
        "reservation/pricing.py": PRICING_PY,
        "reservation/store.py": STORE_PY_BUGGY,
        "reservation/service.py": SERVICE_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"reservation/store.py": STORE_PY_GOLD},
)
