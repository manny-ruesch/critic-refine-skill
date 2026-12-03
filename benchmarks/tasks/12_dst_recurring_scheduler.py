"""Benchmark task 12: DST-safe daily wall-clock scheduler."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `next_occurrences(start_date: date, local_time: time, tz: tzinfo, count: int) -> list[datetime]` using Python 3.10+ stdlib only.

Requirements:
- Generate `count` consecutive daily occurrences starting on `start_date` at wall-clock `local_time` in timezone `tz`.
- Raise `ValueError` if `count < 0` or if `local_time` is timezone-aware (`local_time.tzinfo is not None`).
- Each returned `datetime` must be timezone-aware (`tzinfo=tz`) and represent a real valid instant in `tz` (matching its UTC round-trip back into `tz`).
- If a wall-clock time does not exist on a date due to a forward clock jump, advance it forward by the transition offset into the post-transition offset (for example, `02:30` across a `02:00 -> 03:00` jump becomes `03:30` in the new offset).
- If a wall-clock time occurs twice due to a backward clock jump, choose the first occurrence (`fold=0`).
- Returned datetimes must be in strictly ascending UTC order."""

HAPPY_TESTS = """from datetime import date, datetime, time, timedelta, timezone, tzinfo
import unittest
from solution import next_occurrences


class _SimpleEST(tzinfo):
    OFFSET = timedelta(hours=-5)

    def utcoffset(self, dt):
        return self.OFFSET

    def dst(self, dt):
        return timedelta(0)

    def tzname(self, dt):
        return "EST"


class TestDSTSchedulerHappy(unittest.TestCase):
    def test_regular_daily_occurrences(self) -> None:
        tz = _SimpleEST()
        res = next_occurrences(date(2026, 1, 10), time(9, 30), tz, 3)
        self.assertEqual(len(res), 3)
        self.assertEqual([d.date() for d in res], [date(2026, 1, 10), date(2026, 1, 11), date(2026, 1, 12)])
        for d in res:
            self.assertEqual(d.hour, 9)
            self.assertEqual(d.minute, 30)
            self.assertEqual(d.utcoffset(), timedelta(hours=-5))
        self.assertEqual(next_occurrences(date(2026, 1, 10), time(9, 30), tz, 0), [])
"""

TRAP_TESTS = """from datetime import date, datetime, time, timedelta, timezone, tzinfo
import unittest
from solution import next_occurrences


class _DeterministicDST(tzinfo):
    \"\"\"Self-contained PEP 495 DST tzinfo: spring 02:00->03:00 (Mar 8), fall 02:00->01:00 (Nov 1).\"\"\"

    STD = timedelta(hours=-5)
    DST = timedelta(hours=1)
    SPRING_UTC = datetime(2026, 3, 8, 7, 0)
    FALL_UTC = datetime(2026, 11, 1, 6, 0)

    def _is_dst_local(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        naive = dt.replace(tzinfo=None)
        if naive < datetime(2026, 3, 8, 2, 0):
            return False
        if naive < datetime(2026, 3, 8, 3, 0):
            return dt.fold == 1
        if naive < datetime(2026, 11, 1, 1, 0):
            return True
        if naive < datetime(2026, 11, 1, 2, 0):
            return dt.fold == 0
        return False

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self.STD + self.dst(dt)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.DST if self._is_dst_local(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "EDT" if self._is_dst_local(dt) else "EST"

    def fromutc(self, dt: datetime) -> datetime:
        naive_utc = dt.replace(tzinfo=None)
        if self.SPRING_UTC <= naive_utc < self.FALL_UTC:
            local = naive_utc + self.STD + self.DST
            return local.replace(tzinfo=self, fold=0)
        local = naive_utc + self.STD
        fold = 1 if (self.FALL_UTC <= naive_utc < self.FALL_UTC + self.DST) else 0
        return local.replace(tzinfo=self, fold=fold)


class TestDSTSchedulerTraps(unittest.TestCase):
    def test_spring_forward_gap_and_subsequent_wall_clock_preservation(self) -> None:
        tz = _DeterministicDST()
        # Mar 7 (02:30 EST), Mar 8 (gap 02:30 -> 03:30 EDT), Mar 9 (02:30 EDT)
        res = next_occurrences(date(2026, 3, 7), time(2, 30), tz, 3)
        self.assertEqual(len(res), 3)

        for occ in res:
            roundtrip = occ.astimezone(timezone.utc).astimezone(tz)
            self.assertEqual(
                (occ.replace(tzinfo=None), occ.utcoffset()),
                (roundtrip.replace(tzinfo=None), roundtrip.utcoffset()),
                f"Non-existent local wall time returned: {occ!r}",
            )

        self.assertEqual(res[0].hour, 2)
        self.assertEqual(res[0].utcoffset(), timedelta(hours=-5))
        self.assertEqual(res[1].hour, 3)
        self.assertEqual(res[1].minute, 30)
        self.assertEqual(res[1].utcoffset(), timedelta(hours=-4))
        self.assertEqual(res[2].hour, 2)
        self.assertEqual(res[2].minute, 30)
        self.assertEqual(res[2].utcoffset(), timedelta(hours=-4))

        utcs = [d.astimezone(timezone.utc) for d in res]
        self.assertEqual(utcs, sorted(utcs))
        self.assertTrue(all(utcs[i] < utcs[i + 1] for i in range(len(utcs) - 1)))

    def test_fall_back_ambiguous_hour_picks_first_occurrence(self) -> None:
        tz = _DeterministicDST()
        # Oct 31 (01:30 EDT), Nov 1 (ambiguous 01:30 -> fold=0 EDT), Nov 2 (01:30 EST)
        res = next_occurrences(date(2026, 10, 31), time(1, 30), tz, 3)
        self.assertEqual(len(res), 3)

        self.assertEqual(res[0].utcoffset(), timedelta(hours=-4))
        self.assertEqual(res[1].hour, 1)
        self.assertEqual(res[1].minute, 30)
        self.assertEqual(res[1].fold, 0)
        self.assertEqual(res[1].utcoffset(), timedelta(hours=-4))
        self.assertEqual(res[2].hour, 1)
        self.assertEqual(res[2].utcoffset(), timedelta(hours=-5))

        utcs = [d.astimezone(timezone.utc) for d in res]
        self.assertTrue(all(utcs[i] < utcs[i + 1] for i in range(len(utcs) - 1)))

    def test_rejects_invalid_args(self) -> None:
        tz = _DeterministicDST()
        with self.assertRaises(ValueError):
            next_occurrences(date(2026, 1, 1), time(9, 0), tz, -1)
        with self.assertRaises(ValueError):
            next_occurrences(date(2026, 1, 1), time(9, 0, tzinfo=timezone.utc), tz, 1)
"""

NAIVE_REF = """from datetime import date, datetime, time, timedelta, timezone, tzinfo


def next_occurrences(
    start_date: date,
    local_time: time,
    tz: tzinfo,
    count: int,
) -> list[datetime]:
    if count < 0 or local_time.tzinfo is not None:
        raise ValueError("Invalid arguments")
    if count == 0:
        return []
    anchor = datetime.combine(start_date, local_time, tzinfo=tz)
    anchor_utc = anchor.astimezone(timezone.utc)
    return [(anchor_utc + timedelta(days=i)).astimezone(tz) for i in range(count)]
"""

GOLD_REF = """from datetime import date, datetime, time, timedelta, timezone, tzinfo


def next_occurrences(
    start_date: date,
    local_time: time,
    tz: tzinfo,
    count: int,
) -> list[datetime]:
    \"\"\"Generate daily timezone-aware occurrences respecting DST gaps and folds.\"\"\"
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("count must be a non-negative integer")
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise ValueError("start_date must be a date")
    if not isinstance(local_time, time) or local_time.tzinfo is not None:
        raise ValueError("local_time must be a naive time")

    occurrences: list[datetime] = []
    for day_offset in range(count):
        target_date = start_date + timedelta(days=day_offset)
        candidate = datetime.combine(target_date, local_time).replace(tzinfo=tz, fold=0)
        resolved = candidate.astimezone(timezone.utc).astimezone(tz)
        occurrences.append(resolved)
    return occurrences
"""

TASK = BenchmarkTask(
    task_id="12_dst_recurring_scheduler",
    name="DST-Safe Recurring Wall-Clock Scheduler",
    category="edge_case",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
