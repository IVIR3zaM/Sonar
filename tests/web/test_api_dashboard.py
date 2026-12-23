"""Tests for GET /api/dashboard (SPEC §9, §13): the dashboard as JSON."""

import sqlite3
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from sonar.cashflow.service import load_dashboard
from sonar.categorization.store import load_stored_taxonomy
from sonar.db import connect
from sonar.debts.model import Loan, MatchRule
from sonar.debts.store import add_debt
from sonar.utilities.model import BillingPeriod, Meter, Reading
from sonar.utilities.store import add_meter, add_period, add_reading
from sonar.web.api.cashflow import _jsonable
from sonar.web.app import create_app
from tests.seed import seed

TODAY = date(2026, 9, 10)


def _client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "t.db"
    seed(db_path)
    client = TestClient(create_app(db_path, today=lambda: TODAY))
    client.db_path = db_path
    return client


def _expected_board(db_path: Path):
    conn = connect(db_path)
    try:
        return load_dashboard(conn, load_stored_taxonomy(conn).categories, TODAY)
    finally:
        conn.close()


def test_fixed_breakdown_matches_dashboard_without_salary_day(tmp_path):
    with _client(tmp_path) as client:
        body = client.get("/api/dashboard").json()
        board = _expected_board(client.db_path)

    assert board.salary_day is None
    assert isinstance(body["fixed_breakdown"], dict)
    assert body["fixed_breakdown"] == _jsonable(board.fixed_breakdown)


def test_fixed_breakdown_payment_end_dates_are_iso_or_null(tmp_path):
    with _client(tmp_path) as client:
        assert (
            client.post(
                "/recurring",
                data={
                    "name": "Rent",
                    "amount": "500.00",
                    "interval_months": "1",
                    "day": "15",
                    "starts_on": "2026-01-15",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert (
            client.post(
                "/debts/installments",
                data={
                    "name": "Sofa",
                    "total": "600.00",
                    "rate": "100.00",
                    "interval_months": "1",
                    "first_payment_date": "2026-09-20",
                    "payments_count": "6",
                    "match_field": "counterparty",
                    "match_value": "Sofa Shop",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        breakdown = client.get("/api/dashboard").json()["fixed_breakdown"]

    payments = {
        payment["name"]: payment for group in breakdown["groups"] for payment in group["payments"]
    }
    assert payments["Sofa"]["monthly_cents"] == 10000
    assert payments["Sofa"]["ends_on"] == "2027-02-20"
    assert payments["Rent"]["ends_on"] is None


def test_bare_minimum_matches_dashboard_without_a_balance(tmp_path):
    db_path = tmp_path / "bare.db"
    seed(
        db_path,
        '[[category]]\nname = "Salary"\ntype = "income"\n'
        '[[category]]\nname = "Groceries"\ntype = "lights_on"\n'
        '[[rule]]\ncategory = "Salary"\ncounterparty = "Employer"\n'
        '[[rule]]\ncategory = "Groceries"\ncounterparty = "Shop"\n',
    )
    _add_salary_credits(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE transactions SET amount_cents = -3100, category = 'Groceries', "
            "counterparty = 'Shop' "
            "WHERE booking_date = '2026-06-26'"
        )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(db_path, today=lambda: TODAY)) as client:
        client.put("/api/settings", json={"salary_day": 26})
        body = client.get("/api/dashboard").json()
    board = _expected_board(db_path)

    assert board.bare_minimum is not None
    assert body["bare_minimum"] == _jsonable(board.bare_minimum)
    assert body["bare_minimum_hint"] is None


def test_bare_minimum_without_salary_day_has_setup_hint(tmp_path):
    with _client(tmp_path) as client:
        body = client.get("/api/dashboard").json()

    assert body["bare_minimum"] is None
    assert body["bare_minimum_hint"] == "salary_day"


def test_without_a_salary_day_the_forecast_keys_are_null(tmp_path):
    with _client(tmp_path) as client:
        body = client.get("/api/dashboard").json()

    assert body["salary_day"] is None
    for key in ("payday", "days_to_payday", "window_days", "expected_cents", "projection", "light"):
        assert body[key] is None
    assert body["balance"] is None
    assert body["due"] == []
    assert body["debts"] == []


def test_with_salary_day_balance_and_manual_payment_matches_load_dashboard(tmp_path):
    with _client(tmp_path) as client:
        client.put("/api/settings", json={"salary_day": 26})
        client.post("/api/settings/balance", json={"amount_cents": 100_000, "as_of": "2026-09-10"})
        client.post(
            "/api/recurring",
            json={
                "name": "Rent",
                "amount_cents": 50_000,
                "interval_months": 1,
                "day": 15,
                "starts_on": "2026-01-01",
            },
        )
        response = client.get("/api/dashboard")
        board = _expected_board(client.db_path)

    body = response.json()
    assert response.status_code == 200
    assert body["payday"] == "2026-09-25" == board.payday.isoformat()
    assert body["balance"] == {"as_of": "2026-09-10", "amount_cents": 100_000, "source": "manual"}
    assert body["expected_cents"] == board.expected_cents == 50_000
    assert body["due"] == [{"name": "Rent", "due_date": "2026-09-15", "amount_cents": 50_000}]
    assert body["due_total_cents"] == board.due_total_cents


def test_debts_are_objects_with_name_and_remaining_cents(tmp_path):
    with _client(tmp_path) as client:
        conn = sqlite3.connect(client.db_path)
        try:
            add_debt(
                conn,
                Loan(
                    name="Car loan",
                    balance_cents=1_000_000,
                    balance_as_of=date(2026, 9, 1),
                    rate_cents=100_000,
                    interest_bp=None,
                    match=MatchRule("counterparty", "Fake Bank"),
                ),
            )
        finally:
            conn.close()
        body = client.get("/api/dashboard").json()

    assert [d["name"] for d in body["debts"]] == ["Car loan"]
    assert set(body["debts"][0]) == {"name", "remaining_cents"}
    assert body["debts_total_cents"] == sum(d["remaining_cents"] for d in body["debts"])


def _add_salary_credits(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        for n, (booked, cents) in enumerate(
            (("2026-06-26", 200_000), ("2026-07-24", 250_000), ("2026-08-26", 230_000))
        ):
            conn.execute(
                """
                INSERT INTO transactions (
                    source, account, booking_date, value_date, amount_cents, currency,
                    counterparty, purpose, iban, mandate_ref, creditor_id, raw_row,
                    fingerprint, occurrence, category
                ) VALUES ('test', 'acc', ?, ?, ?, 'EUR', 'Employer', '', NULL, NULL, NULL,
                    'raw', ?, 1, 'Salary')
                """,
                (booked, booked, cents, f"fp{n}"),
            )
        conn.commit()
    finally:
        conn.close()


def test_expected_income_and_cycles_match_load_dashboard(tmp_path):
    db_path = tmp_path / "t.db"
    seed(
        db_path,
        '[[category]]\nname = "Salary"\ntype = "income"\n'
        '[[rule]]\ncategory = "Salary"\ncounterparty = "Employer"\n',
    )
    _add_salary_credits(db_path)
    with TestClient(create_app(db_path, today=lambda: TODAY)) as client:
        client.put("/api/settings", json={"salary_day": 26})
        client.post("/api/settings/balance", json={"amount_cents": 100_000, "as_of": "2026-09-10"})
        body = client.get("/api/dashboard").json()
    board = _expected_board(db_path)

    assert board.expected_income is not None
    assert body["expected_income"] == {
        "salary_cents": 200_000,
        "recurring_cents": board.expected_income.recurring_cents,
        "total_cents": board.expected_income.total_cents,
    }
    assert "months" not in body["fixed_costs"]
    cycles = body["fixed_costs"]["cycles"]
    assert len(cycles) == 13
    assert cycles == [
        {
            "start": c.start.isoformat(),
            "end": c.end.isoformat(),
            "kind": c.kind,
            "booked_cents": c.booked_cents,
            "forecast_cents": c.forecast_cents,
        }
        for c in board.fixed_costs.cycles
    ]


def test_without_a_salary_day_expected_income_is_null_and_cycles_are_empty(tmp_path):
    with _client(tmp_path) as client:
        body = client.get("/api/dashboard").json()

    assert body["expected_income"] is None
    assert body["fixed_costs"]["cycles"] == []
    assert "months" not in body["fixed_costs"]


def test_utilities_lists_the_projected_settlement_per_meter(tmp_path):
    with _client(tmp_path) as client:
        conn = connect(client.db_path)
        try:
            meter_id = add_meter(conn, Meter("Power", "electricity"))
            add_period(
                conn,
                meter_id,
                BillingPeriod(
                    start_date=date(2026, 9, 1),
                    settlement_date=date(2026, 12, 31),
                    base_fee_cents=0,
                    unit_price_micro=100_000,
                    state_factor_e4=None,
                    calorific_value_e4=None,
                    advance_cents=0,
                    expected_usage=21_900,  # 60 kWh a day
                    category=None,
                ),
            )
            add_reading(conn, meter_id, Reading(date(2026, 9, 1), 0))
            add_reading(conn, meter_id, Reading(date(2026, 9, 11), 600_000))
        finally:
            conn.close()
        body = client.get("/api/dashboard").json()
        board = _expected_board(client.db_path)

    [expected] = board.utilities
    assert body["utilities"] == [
        {
            "meter_name": "Power",
            "settlement_date": "2026-12-31",
            "debit_date": "2026-12-31",
            "settlement_cents": -73_200,
            "worst_settlement_cents": -73_200,
            "suggested_advance_cents": expected.suggested_advance_cents,
            "advance_mode": "flexible",
            "remaining_advance_dates": [],
            "remaining_advances_cents": expected.remaining_advances_cents,
        }
    ]


def test_utilities_is_empty_without_a_current_period(tmp_path):
    with _client(tmp_path) as client:
        body = client.get("/api/dashboard").json()

    assert body["utilities"] == []


def test_early_salary_moves_dashboard_payday_and_cycles(tmp_path):
    from sonar.cashflow.store import save_settings, set_manual_balance
    from tests.cashflow.test_service import _insert_tx, _monthly

    today = date(2026, 12, 23)
    db_path = tmp_path / "early.db"
    seed(
        db_path,
        '[[category]]\nname = "Salary"\ntype = "income"\n'
        '[[rule]]\ncategory = "Salary"\ncounterparty = "Employer"\n',
    )
    with connect(db_path) as conn:
        save_settings(conn, 26, -50_000)
        set_manual_balance(conn, today, 100_000, today)
        for booked, cents in (
            ("2026-09-25", 210_000),
            ("2026-10-26", 200_000),
            ("2026-11-26", 190_000),
            ("2026-12-18", 230_000),
        ):
            _insert_tx(conn, booked, cents, counterparty="Employer", category="Salary")
        _insert_tx(conn, "2026-12-20", -5_000, category="Groceries")
        _monthly(conn, "Rent", 5, 50_000)
    with TestClient(create_app(db_path, today=lambda: today)) as client:
        body = client.get("/api/dashboard").json()
    assert body["payday"] == "2027-01-26"
    assert body["days_to_payday"] == 34
    assert body["window_days"] == 33
    cycles = body["fixed_costs"]["cycles"]
    assert (cycles[6]["start"], cycles[6]["end"]) == ("2026-12-18", "2027-01-25")
    assert cycles[5]["end"] == "2026-12-17"
    assert cycles[7]["start"] == "2027-01-26"
