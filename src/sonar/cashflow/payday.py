"""Salary cycle math (SPEC §8, §9).

Payday is the booked salary date within ten days of the promised day, falling
back to the weekend-adjusted salary day (public holidays are out of scope,
SPEC §8). A cycle runs from one payday to the day before the next. Pure functions
only: `today` is always passed in, never read from the clock.
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

# Bookings and weekend adjustment can cross month boundaries in either direction.
# Search neighbouring salary months in chronological order for next, reverse for previous.
PAYDAY_TOLERANCE = timedelta(days=10)

SATURDAY = 5
SUNDAY = 6


def payday_in(year: int, month: int, salary_day: int) -> date:
    """The payday for one calendar month.

    Clamp `salary_day` to the month's last day (months don't all have 31
    days), then move a Saturday back 1 day and a Sunday back 2, so payday is
    always a banking day (SPEC §8).
    """
    if not 1 <= salary_day <= 31:
        raise ValueError(f"salary_day must be within 1..31, got {salary_day}")
    last_day = calendar.monthrange(year, month)[1]
    raw = date(year, month, min(salary_day, last_day))
    weekday = raw.weekday()
    if weekday == SATURDAY:
        return raw - timedelta(days=1)
    if weekday == SUNDAY:
        return raw - timedelta(days=2)
    return raw


def actual_payday(year: int, month: int, salary_day: int, paydays: Sequence[date]) -> date:
    """Booked salary within ten days of the promised payday, or the promised day."""
    promised = payday_in(year, month, salary_day)
    return next((day for day in paydays if abs(day - promised) <= PAYDAY_TOLERANCE), promised)


def next_payday(today: date, salary_day: int, paydays: Sequence[date] = ()) -> date:
    """First payday strictly after `today`."""
    for offset in range(-1, 3):
        year, month = _add_months(today.year, today.month, offset)
        candidate = actual_payday(year, month, salary_day, paydays)
        if candidate > today:
            return candidate
    # Paydays occur roughly monthly, so the search always finds a later one.
    raise ValueError("no payday found in the search window")


def previous_payday(today: date, salary_day: int, paydays: Sequence[date] = ()) -> date:
    """Latest payday on or before `today`."""
    for offset in range(1, -3, -1):
        year, month = _add_months(today.year, today.month, offset)
        candidate = actual_payday(year, month, salary_day, paydays)
        if candidate <= today:
            return candidate
    raise ValueError("no payday found in the search window")


@dataclass(frozen=True)
class Cycle:
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1  # inclusive of both ends


def current_cycle(today: date, salary_day: int, paydays: Sequence[date] = ()) -> Cycle:
    """The cycle `today` falls in: previous payday up to the day before the next."""
    start = previous_payday(today, salary_day, paydays)
    end = next_payday(today, salary_day, paydays) - timedelta(days=1)
    return Cycle(start, end)


def complete_cycles(
    today: date, salary_day: int, count: int, paydays: Sequence[date] = ()
) -> tuple[Cycle, ...]:
    """The `count` full cycles before the current one, most recent first, contiguous."""
    cycles = []
    end = current_cycle(today, salary_day, paydays).start - timedelta(days=1)
    for _ in range(count):
        start = previous_payday(end, salary_day, paydays)
        cycles.append(Cycle(start, end))
        end = start - timedelta(days=1)
    return tuple(cycles)


def next_cycles(
    today: date, salary_day: int, count: int, paydays: Sequence[date] = ()
) -> tuple[Cycle, ...]:
    """The `count` cycles after the current one, oldest first, contiguous."""
    cycles = []
    start = current_cycle(today, salary_day, paydays).end + timedelta(days=1)
    for _ in range(count):
        end = next_payday(start, salary_day, paydays) - timedelta(days=1)
        cycles.append(Cycle(start, end))
        start = end + timedelta(days=1)
    return tuple(cycles)


def _add_months(year: int, month: int, offset: int) -> tuple[int, int]:
    # 0-based month arithmetic so it carries across year boundaries cleanly.
    total = (month - 1) + offset
    return year + total // 12, total % 12 + 1
