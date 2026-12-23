"""DB shell for the dashboard (SPEC §9): gathers every figure the page shows.

The pure pieces (payday, forecast, lights_on, debts) do the math; this
module only reads the stored data and wires them together, so the web layer
renders a single `Dashboard` and never repeats a forecast rule.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal

from sonar.cashflow import forecast, income, lights_on, payday
from sonar.cashflow.balance import BalanceEntry
from sonar.cashflow.bare_minimum import (
    BareMinimum,
    DebtEnd,
    bare_minimum,
    cycle_income,
    occasional_per_month,
)
from sonar.cashflow.forecast import DueItem, FixedCosts, FixedSource, Projection, SupplierDates
from sonar.cashflow.income import ExpectedIncome
from sonar.cashflow.lights_on import LightsOnForecast
from sonar.cashflow.monthly import (
    Ledger,
    MonthlySpending,
    Upcoming,
    adjacent_months,
    ledger,
    monthly_spending,
    payment_months,
    period_for,
    salary_paydays,
)
from sonar.cashflow.store import current_balance, load_settings
from sonar.categorization import groups
from sonar.categorization.store import transactions_with_category, uncategorized_count
from sonar.debts import model
from sonar.debts.model import Installment
from sonar.debts.payoff import LadderDebt, PayoffStep, payoff_ladder
from sonar.debts.store import DebtView, debt_overview, remaining_cents
from sonar.recurring.detect import Row, detect_income
from sonar.recurring.store import RecurringPayment, list_payments
from sonar.transactions import ParsedTransaction
from sonar.utilities.service import (
    MeterCashflow,
    SettlementSummary,
    meter_cashflows,
    settlement_summaries,
)


@dataclass(frozen=True)
class Dashboard:
    salary_day: int | None
    payday: date | None
    days_to_payday: int | None
    balance: BalanceEntry | None
    # The balance's as-of date: every estimate starts from it (SPEC §13).
    estimated_from: date | None
    overdraft_limit_cents: int
    due: list[DueItem]
    due_total_cents: int
    # Recurring income expected before payday, named by category (SPEC §13).
    inflows: list[DueItem]
    inflow_total_cents: int
    window_days: int | None
    lights_on_categories: tuple[str, ...]
    occasional_categories: tuple[str, ...]
    lights_on: LightsOnForecast | None
    # The same months' figures for a single day: what `lights_on` multiplies
    # by `window_days`, and what the Keep the lights on page shows.
    lights_on_daily: LightsOnForecast | None
    # Balance + inflows - due - expected lights-on spending: the margin (or, negative,
    # the shortfall) against 0 at payday.
    expected_cents: int | None
    projection: Projection | None
    light: Literal["green", "yellow", "red"] | None
    # Best recent salary plus recurring income per month; None without salary history.
    expected_income: ExpectedIncome | None
    fixed_costs: FixedCosts
    fixed_breakdown: forecast.FixedBreakdown
    bare_minimum: BareMinimum | None
    # Quoted so the category-string guard does not mistake setup hints for groups.
    bare_minimum_hint: "Literal['salary_day', 'income', 'lights_on'] | None"  # noqa: UP037
    debts: list[tuple[str, int]]
    debts_total_cents: int
    # Projected utility settlements as of the estimate date; those inside the window
    # are also in `due` or `inflows`.
    utilities: list[SettlementSummary]
    uncategorized_count: int


@dataclass(frozen=True)
class Payoff:
    estimate_date: date
    steps: tuple[PayoffStep, ...]
    # The fixed payments' own range, kept for the page when there are no steps.
    before_min_cents: int
    before_max_cents: int


def load_payoff(conn: sqlite3.Connection, today: date) -> Payoff:
    """The payoff ladder over the fixed payments current at the estimate date.

    The range comes from the same rows as the dashboard's Fixed costs table, so
    "now" reads the same on both pages.
    """
    balance = current_balance(conn)
    estimate_date = today if balance is None else balance.as_of
    categorized_rows = transactions_with_category(conn)
    views = debt_overview(conn, estimate_date)
    payments = list_payments(conn)
    links = _advance_links(payments, views, meter_cashflows(conn, estimate_date))
    labelled = _labelled_fixed_sources(payments, views, categorized_rows, links)
    sources = tuple(source for _, source in labelled)
    rows = forecast.fixed_costs(sources, estimate_date).rows
    now_min, now_max = forecast.fixed_range(rows)
    open_views = [view for view in views if not view.status.paid_off]
    ladder = payoff_ladder([_ladder_debt(view) for view in open_views], now_min, now_max)
    return Payoff(estimate_date, ladder, now_min, now_max)


def _ladder_debt(view: DebtView) -> LadderDebt:
    debt, status = view.debt, view.status
    if isinstance(debt, Installment):
        kind: Literal["installment", "loan"] = "installment"
        interval_months, end_date = debt.interval_months, status.end_date
    else:
        kind, interval_months, end_date = "loan", 1, status.payoff_date
    return LadderDebt(
        id=view.id,
        kind=kind,
        name=debt.name,
        remaining_cents=remaining_cents(view),
        rate_cents=debt.rate_cents,
        interval_months=interval_months,
        end_date=end_date,
    )


def load_dashboard(
    conn: sqlite3.Connection, category_types: dict[str, str], today: date
) -> Dashboard:
    """Everything the dashboard shows, estimated from the balance's date.

    `today` only counts the calendar days to payday; the estimates follow the
    data, which may end before today.
    """
    settings = load_settings(conn)
    balance = current_balance(conn)
    estimate_date = today if balance is None else balance.as_of
    rows = transactions_with_category(conn)
    paydays = [day for day in salary_paydays(rows) if day <= estimate_date]
    views = debt_overview(conn, estimate_date)
    payments = list_payments(conn)
    cashflows = meter_cashflows(conn, estimate_date)
    links = _advance_links(payments, views, cashflows)
    labelled = _labelled_fixed_sources(payments, views, rows, links)
    sources = tuple(source for _, source in labelled)
    remaining = [(view.debt.name, remaining_cents(view)) for view in views]
    utilities = settlement_summaries(conn, estimate_date)
    fixed_costs = _fixed_costs(
        sources, rows, category_types, settings.salary_day, estimate_date, paydays
    )
    minimum, minimum_hint = _bare_minimum(
        fixed_costs,
        rows,
        category_types,
        settings.salary_day,
        balance,
        views,
        estimate_date,
        paydays,
    )
    board = Dashboard(
        salary_day=settings.salary_day,
        payday=None,
        days_to_payday=None,
        balance=balance,
        estimated_from=None if balance is None else balance.as_of,
        overdraft_limit_cents=settings.overdraft_limit_cents,
        due=[],
        due_total_cents=0,
        inflows=[],
        inflow_total_cents=0,
        window_days=None,
        lights_on_categories=_names_of_type(category_types, groups.LIGHTS_ON),
        occasional_categories=_names_of_type(category_types, groups.OCCASIONAL),
        lights_on=None,
        lights_on_daily=None,
        expected_cents=None,
        projection=None,
        light=None,
        expected_income=None,
        fixed_costs=fixed_costs,
        fixed_breakdown=forecast.fixed_breakdown(labelled, estimate_date),
        bare_minimum=minimum,
        bare_minimum_hint=minimum_hint,
        debts=remaining,
        debts_total_cents=sum(cents for _, cents in remaining),
        utilities=utilities,
        uncategorized_count=uncategorized_count(conn),
    )
    if settings.salary_day is None or balance is None:
        # Without both there is nothing to project from; the rest of the page
        # is still useful, so only the forecast part stays empty.
        return board

    # The balance already contains everything booked up to its own date, so
    # the forecast covers the cycle that date is in, even when that cycle's
    # payday is already behind today.
    next_payday = payday.next_payday(estimate_date, settings.salary_day, paydays)
    start = estimate_date + timedelta(days=1)
    end = next_payday - timedelta(days=1)
    window_days = (end - start).days + 1
    window = _window_forecast(
        rows,
        category_types,
        settings.salary_day,
        balance,
        end,
        sources,
        utilities,
        cashflows,
        links,
    )
    due_total = sum(item.amount_cents for item in window.due)
    inflows = window.inflows + window.refunds
    inflow_total = sum(item.amount_cents for item in inflows)
    lights = window.lights_on
    lights_range = None if lights is None else (lights.low_cents, lights.high_cents)
    projection = forecast.project(balance.amount_cents, due_total, lights_range, inflow_total)
    lights_expected = 0 if lights is None else lights.expected_cents
    return replace(
        board,
        payday=next_payday,
        days_to_payday=(next_payday - today).days,
        due=window.due,
        due_total_cents=due_total,
        inflows=inflows,
        inflow_total_cents=inflow_total,
        window_days=window_days,
        lights_on=lights,
        lights_on_daily=window.lights_on_daily,
        expected_cents=balance.amount_cents + inflow_total - due_total - lights_expected,
        projection=projection,
        light=forecast.traffic_light(projection, settings.overdraft_limit_cents),
        expected_income=income.expected_income(
            rows, category_types, settings.salary_day, estimate_date, paydays
        ),
    )


@dataclass(frozen=True)
class _WindowForecast:
    due: list[DueItem]
    inflows: list[DueItem]
    refunds: list[DueItem]
    lights_on: LightsOnForecast | None
    lights_on_daily: LightsOnForecast | None


def _window_forecast(
    rows: list[Row],
    category_types: dict[str, str],
    salary_day: int,
    balance: BalanceEntry,
    end: date,
    sources: tuple[FixedSource, ...],
    utilities: list[SettlementSummary],
    cashflows: list[MeterCashflow],
    links: dict[int, AdvanceLink],
) -> _WindowForecast:
    estimate_date = balance.as_of
    start = estimate_date + timedelta(days=1)
    window_days = (end - start).days + 1
    settlements = _settlements(utilities, cashflows, start, end)
    linked_meters = {link.meter_id for link in links.values()}
    due = (
        forecast.fixed_due(sources, start, end)
        + [
            replace(item, amount_cents=-item.amount_cents)
            for item in settlements
            if item.amount_cents < 0
        ]
        + _advances(cashflows, linked_meters, start, end)
    )
    inflows = _inflows(rows, category_types, salary_day, estimate_date, start, end)
    until = lights_on.last_known_day(rows, balance.as_of)
    months = (
        [] if until is None else lights_on.month_spends(rows, category_types, salary_day, until)
    )
    return _WindowForecast(
        due=due,
        inflows=inflows,
        refunds=[item for item in settlements if item.amount_cents > 0],
        lights_on=lights_on.lights_on_forecast(months, window_days),
        lights_on_daily=lights_on.lights_on_forecast(months, 1),
    )


def _bare_minimum(
    costs: FixedCosts,
    rows: list[Row],
    category_types: dict[str, str],
    salary_day: int | None,
    balance: BalanceEntry | None,
    views: list[DebtView],
    estimate_date: date,
    paydays: list[date],
) -> "tuple[BareMinimum | None, Literal['salary_day', 'income', 'lights_on'] | None]":  # noqa: UP037
    if salary_day is None:
        return None, "salary_day"
    income_cents = cycle_income(rows, category_types, salary_day, estimate_date, paydays)
    if income_cents is None:
        return None, groups.INCOME
    until = lights_on.last_known_day(rows, balance.as_of if balance else None)
    months = (
        [] if until is None else lights_on.month_spends(rows, category_types, salary_day, until)
    )
    daily = lights_on.lights_on_forecast(months, 1)
    if daily is None:
        return None, groups.LIGHTS_ON
    last_end = max(cycle.end for cycle in costs.cycles if cycle.kind == "forecast")
    txs = [tx for tx, _ in rows]
    debt_due = forecast.fixed_due(
        [_debt_source(view, txs) for view in views],
        estimate_date + timedelta(days=1),
        last_end,
    )
    debt_ends = []
    for view in views:
        if view.status.paid_off:
            continue
        debt = _ladder_debt(view)
        if debt.end_date is not None:
            debt_ends.append(DebtEnd(debt.name, debt.kind, debt.end_date, debt.rate_cents))
    return bare_minimum(
        costs.cycles,
        daily.expected_cents,
        debt_due,
        debt_ends,
        income_cents,
        occasional_per_month(months),
        estimate_date,
    ), None


def _fixed_costs(
    sources: tuple[FixedSource, ...],
    rows: list[Row],
    category_types: dict[str, str],
    salary_day: int | None,
    estimate_date: date,
    paydays: list[date],
) -> FixedCosts:
    costs = forecast.fixed_costs(sources, estimate_date)
    if salary_day is None:
        return costs
    cycles = forecast.cycle_costs(sources, rows, category_types, salary_day, estimate_date, paydays)
    return replace(costs, cycles=cycles)


@dataclass(frozen=True)
class LightsOnView:
    """What the Keep the lights on page shows: the latest months and their daily average."""

    categories: tuple[str, ...]
    months: list[lights_on.MonthSpend]
    daily: LightsOnForecast | None
    salary_months: bool


def load_lights_on(conn: sqlite3.Connection, category_types: dict[str, str]) -> LightsOnView:
    """The last 24 complete months and the daily average learned from the latest ones."""
    rows = transactions_with_category(conn)
    salary_day = load_settings(conn).salary_day
    balance = current_balance(conn)
    until = lights_on.last_known_day(rows, balance.as_of if balance else None)
    months = (
        [] if until is None else lights_on.month_spends(rows, category_types, salary_day, until)
    )
    return LightsOnView(
        categories=_names_of_type(category_types, groups.LIGHTS_ON),
        months=months[-24:],
        daily=lights_on.lights_on_forecast(months, 1),
        salary_months=salary_day is not None,
    )


@dataclass(frozen=True)
class MonthlyView:
    """What the Monthly page shows: one month's spending and the months around it."""

    spending: MonthlySpending
    months: list[date]  # every month with a payment, newest first
    selected: date
    older: date | None
    newer: date | None
    salary_months: bool
    upcoming: Upcoming | None
    ledger: Ledger


def load_monthly(
    conn: sqlite3.Connection, category_types: dict[str, str], today: date, month: date | None
) -> MonthlyView:
    """The spending of `month`, or of the latest month with payments when it is None."""
    rows = transactions_with_category(conn)
    salary_day = load_settings(conn).salary_day
    paydays = salary_paydays(rows)
    months = payment_months(rows, salary_day, paydays)
    if month is None:
        # The latest month with data rather than the clock's: exports are
        # often weeks old, and an empty current month would open the page.
        selected = months[0] if months else today.replace(day=1)
    else:
        selected = month
    older, newer = adjacent_months(months, selected)
    period = period_for(selected, salary_day, paydays)
    spending = monthly_spending(rows, category_types, period)
    balance = current_balance(conn)
    upcoming = None
    if (
        salary_day is not None
        and balance is not None
        and period.start <= balance.as_of < period.end
    ):
        estimate_date = balance.as_of
        views = debt_overview(conn, estimate_date)
        payments = list_payments(conn)
        cashflows = meter_cashflows(conn, estimate_date)
        links = _advance_links(payments, views, cashflows)
        sources = tuple(
            source for _, source in _labelled_fixed_sources(payments, views, rows, links)
        )
        window = _window_forecast(
            rows,
            category_types,
            salary_day,
            balance,
            period.end,
            sources,
            settlement_summaries(conn, estimate_date),
            cashflows,
            links,
        )
        income_by_category: dict[str, int] = {}
        for item in window.inflows:
            income_by_category[item.name] = income_by_category.get(item.name, 0) + item.amount_cents
        upcoming = Upcoming(
            start=estimate_date + timedelta(days=1),
            end=period.end,
            fixed_cents=-sum(item.amount_cents for item in window.due),
            lights_on_cents=0 if window.lights_on is None else -window.lights_on.expected_cents,
            income_by_category=tuple(sorted(income_by_category.items())),
        )
    return MonthlyView(
        spending=spending,
        months=months,
        selected=selected,
        older=older,
        newer=newer,
        salary_months=salary_day is not None,
        upcoming=upcoming,
        ledger=ledger(spending, upcoming),
    )


def _names_of_type(category_types: dict[str, str], category_type: str) -> tuple[str, ...]:
    return tuple(sorted(name for name, type_ in category_types.items() if type_ == category_type))


def _settlements(
    summaries: list[SettlementSummary], cashflows: list[MeterCashflow], start: date, end: date
) -> list[DueItem]:
    """Settlements debited in [start, end]; a refund is positive, a back-payment negative.

    Per meter: the current period's projection and the latest ended period's amount.
    """
    items = [
        DueItem(f"{summary.meter_name} settlement", summary.debit_date, summary.settlement_cents)
        for summary in summaries
    ]
    items += [
        DueItem(f"{flow.meter_name} settlement", flow.ended_debit_date, flow.ended_settlement_cents)
        for flow in cashflows
        if flow.ended_debit_date is not None and flow.ended_settlement_cents is not None
    ]
    return [item for item in items if start <= item.due_date <= end]


def _advances(
    cashflows: list[MeterCashflow], linked_meters: set[int], start: date, end: date
) -> list[DueItem]:
    """A schedule's advances in [start, end], unless a recurring payment is linked to it."""
    return [
        DueItem(f"{flow.meter_name} advance", day, flow.advance_cents)
        for flow in cashflows
        if flow.advance_cents > 0 and flow.meter_id not in linked_meters
        for day in flow.advance_dates
        if start <= day <= end
    ]


@dataclass(frozen=True)
class AdvanceLink:
    """A recurring payment that pays a meter's scheduled advances (SPEC §13 Utilities)."""

    payment_id: int
    payment_name: str
    meter_id: int
    meter_name: str
    supplier: SupplierDates


def advance_links(conn: sqlite3.Connection, today: date) -> dict[int, AdvanceLink]:
    """Payment id to its link, derived on each load from the schedules in force on `today`."""
    return _advance_links(
        list_payments(conn), debt_overview(conn, today), meter_cashflows(conn, today)
    )


def _advance_links(
    payments: list[RecurringPayment], views: list[DebtView], cashflows: list[MeterCashflow]
) -> dict[int, AdvanceLink]:
    """A schedule period in force links to an active payment of its category.

    A payment linked to a debt is the debt's money (SPEC §7), so it never takes advances.
    """
    debt_paid = _linked_payment_ids(views)
    candidates = {
        payment.id: payment
        for payment in payments
        if payment.category is not None and payment.id not in debt_paid
    }
    schedules = {
        flow.meter_id: flow
        for flow in cashflows
        if flow.period is not None
        and flow.period.advance_mode == "schedule"
        and flow.period.category is not None
    }
    pairs = forecast.pair_advances(
        [(payment.id, payment.category) for payment in candidates.values()],
        [(flow.meter_id, flow.category) for flow in schedules.values()],
    )
    return {
        payment_id: AdvanceLink(
            payment_id=payment_id,
            payment_name=candidates[payment_id].name,
            meter_id=meter_id,
            meter_name=schedules[meter_id].meter_name,
            supplier=_supplier(schedules[meter_id]),
        )
        for payment_id, meter_id in pairs.items()
    }


def _supplier(flow: MeterCashflow) -> SupplierDates:
    period = flow.period
    assert period is not None  # only a period in force links
    return SupplierDates(
        start=period.start_date,
        end=max(period.settlement_date, *period.advance_dates),
        dates=period.advance_dates,
        # Already filtered by the meter's bookings, so no last_paid filter applies.
        remaining=flow.advance_dates,
        amount_cents=period.advance_cents,
    )


def _inflows(
    rows: list[Row],
    category_types: dict[str, str],
    salary_day: int,
    estimate_date: date,
    start: date,
    end: date,
) -> list[DueItem]:
    """Recurring income still expected within [start, end], named by category.

    Same occurrence and already-booked rule as the fixed payments, so one
    income series is treated exactly like one fixed source.
    """
    series = detect_income(rows, category_types, salary_day, estimate_date)
    sources = tuple(
        FixedSource(p.category or p.name, (p.schedule,), p.last_paid_date) for p in series
    )
    return forecast.fixed_due(sources, start, end)


def _labelled_fixed_sources(
    payments: list[RecurringPayment],
    views: list[DebtView],
    rows: list[tuple[ParsedTransaction, str | None]],
    links: dict[int, AdvanceLink],
) -> tuple[tuple[str, FixedSource], ...]:
    """Recurring payments plus debt schedules, with each real payment counted once.

    A recurring payment linked to a debt is the same money (SPEC §7), and the
    debt's own schedule knows its end and final rate, so the debt wins. A
    payment linked to a meter's schedule follows the schedule's dates.
    """
    txs = [tx for tx, _ in rows]
    linked_ids = _linked_payment_ids(views)
    recurring = [
        (payment.category or "Other", _recurring_source(payment, links.get(payment.id)))
        for payment in payments
        if payment.id not in linked_ids
    ]
    # A paid-off debt's schedule is empty, which is how it drops out (SPEC §7).
    owed = [
        (
            next(
                (payment.category for payment in view.linked_payments if payment.category),
                None,
            )
            or (model.latest_category(view.debt, rows) if not view.linked_payments else None)
            or ("Installments" if isinstance(view.debt, Installment) else "Loans"),
            _debt_source(view, txs),
        )
        for view in views
    ]
    return tuple(recurring + owed)


def _linked_payment_ids(views: list[DebtView]) -> set[int]:
    return {payment.id for view in views for payment in view.linked_payments}


def _recurring_source(payment: RecurringPayment, link: AdvanceLink | None) -> FixedSource:
    supplier = None if link is None else link.supplier
    return FixedSource(payment.name, payment.periods, payment.last_paid_date, supplier)


def _debt_source(view: DebtView, txs: list[ParsedTransaction]) -> FixedSource:
    return FixedSource(
        view.debt.name,
        model.debt_schedule(view.debt, view.status),
        model.last_payment_date(view.debt, txs),
    )
