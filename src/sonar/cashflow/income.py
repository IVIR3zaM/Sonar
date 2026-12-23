"""Expected monthly income (SPEC §13 Recurring income).

Expected income is the lowest salary of the last 3 complete pay cycles (those
with a salary credit) plus the monthly equivalent of detected recurring income
(benefits and similar).

Cycle boundaries follow booked salaries, with the promised day as fallback.
Salary credits are matched by distance to each cycle start. A credit is salary
when booked within `SALARY_DAY_DISTANCE` days of payday, the same rule that keeps it
out of recurring income. Pure functions only: `estimate_date` is passed in.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from sonar.cashflow.payday import complete_cycles
from sonar.categorization.groups import INCOME
from sonar.recurring.detect import SALARY_DAY_DISTANCE, Row, detect_income

_CYCLES_LOOKED_AT = 3
_MONTHS_PER_YEAR = 12


@dataclass(frozen=True)
class ExpectedIncome:
    salary_cents: int
    recurring_cents: int
    total_cents: int


def expected_income(
    rows: Iterable[Row],
    category_types: dict[str, str],
    salary_day: int,
    estimate_date: date,
    paydays: Sequence[date],
) -> ExpectedIncome | None:
    """None without salary history: recurring income alone is no income estimate."""
    rows = list(rows)
    salary = _lowest_salary(rows, category_types, salary_day, estimate_date, paydays)
    if salary == 0:
        return None
    recurring = _recurring_monthly(rows, category_types, salary_day, estimate_date)
    return ExpectedIncome(salary, recurring, salary + recurring)


def _lowest_salary(
    rows: list[Row],
    category_types: dict[str, str],
    salary_day: int,
    estimate_date: date,
    paydays: Sequence[date],
) -> int:
    credits = [
        (tx.booking_date, tx.amount_cents)
        for tx, category in rows
        if tx.amount_cents > 0 and category_types.get(category or "") == INCOME
    ]
    cycle_starts = [
        cycle.start
        for cycle in complete_cycles(estimate_date, salary_day, _CYCLES_LOOKED_AT, paydays)
    ]
    per_cycle = (
        sum(
            cents for booked, cents in credits if abs((booked - payday).days) <= SALARY_DAY_DISTANCE
        )
        for payday in cycle_starts
    )
    # A cycle without salary credit (history starts later) must not pull the estimate to 0.
    return min((total for total in per_cycle if total > 0), default=0)


def _recurring_monthly(
    rows: list[Row], category_types: dict[str, str], salary_day: int, estimate_date: date
) -> int:
    series = detect_income(rows, category_types, salary_day, estimate_date)
    yearly = sum(
        p.schedule.amount_cents * _MONTHS_PER_YEAR // p.schedule.interval_months for p in series
    )
    # Integer round half up; the total is never negative, so this is exact.
    return (yearly * 2 + _MONTHS_PER_YEAR) // (_MONTHS_PER_YEAR * 2)
