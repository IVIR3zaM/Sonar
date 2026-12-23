# Early salary payday
status: DONE
created: 2026-12-23 · updated: 2026-12-23
goal: a salary that is already booked counts as its month's payday everywhere, so an early salary moves the dashboard to the following payday
verify: uv run pytest -q && uv run ruff check . && uv run ruff format --check .
commit: per-node
push: none
budgets: 2 tries per brief · 2 replans per node
tier: S

## Intent

Goal: When the salary lands before (or after) its promised day, every pay-cycle figure starts the new cycle on the
day the money really came in, as Monthly already does, so the dashboard stops waiting for a salary it already holds.

In scope: one shared "actual payday" rule in `src/sonar/cashflow/payday.py`, used by Monthly and by all cycle
functions; the real salary dates passed from `service.py` into next payday, fixed-cost cycles, expected income and
bare-minimum income; unit, service and API tests; a SPEC §13 bullet.

Out of scope: templates, CSS, migrations, the settings UI, categorization rules, the refund-netting plan, and how a
salary is recognized (still a credit in the `Salary` category).

Constraints: AGENTS.md rules: strict TDD, pure functions with `today` passed in, KISS, anonymized fixtures with
invented amounts, no real names or amounts in tracked files. No template changes, so no visual gate.

Definition of done: with salary day 26, a salary booked 2026-12-18 and a balance as of 2026-12-23, the dashboard and
its API give payday 2027-01-26, and its window, cycles and Monthly's period agree; without a booked salary near a
payday the promised day still rules; the full verify is clean.

## Decisions

- D1 Shared rule: a month's payday is the first `Salary` booking within 10 days of the promised payday, else the promised payday; this is Monthly's existing rule (`src/sonar/cashflow/monthly.py:320-324`), moved to `payday.py` | confirmed
- D2 The dashboard only uses salary bookings up to and including the estimate date; a late or missing salary therefore keeps today's behaviour until it is booked, and a late one then starts its cycle on its booking day | confirmed
- D3 Monthly keeps passing every salary booking, so its pages do not change; dashboard and Monthly agree whenever no salary is booked after the balance date | confirmed
- D4 The bare-minimum income window stays [start − 7, end − 7] and expected salary stays within 7 days of the cycle start, both now measured from the actual paydays | confirmed
- D5 The payday search also covers the neighbouring month on both sides, because a payday can be booked in the month before or after its own; this also corrects the existing miss for salary day 1 on a weekend-moved payday (on 2026-07-31 the previous payday is that day, not 2026-07-01) | confirmed

## Graph

| id | title | type | deps | model | try | rp | status | note |
|----|-------|------|------|-------|-----|----|--------|------|
| N01 | booked salary is the payday | exec | - | gpt-6.1-sol@medium/sonnet | 1 | 1 | DONE | |

## N01 booked salary is the payday
Do: `payday.py` holds `actual_payday(year, month, salary_day, paydays)` and `PAYDAY_TOLERANCE` (10 days): the first
  `Salary` booking within 10 days of the promised payday, else the promised payday. `monthly._payday` calls it.
  `next_payday`, `previous_payday`, `current_cycle`, `complete_cycles`, `next_cycles` take a last parameter
  `paydays: Sequence[date] = ()` and use it for every payday. `forecast.cycle_costs`, `income.expected_income` and
  `bare_minimum.cycle_income` take a required last `paydays`. `service.load_dashboard` computes the booked paydays
  once and passes them to the next payday, `_fixed_costs`, `_bare_minimum` and `expected_income`. `SPEC.md` §13
  gets one bullet, "Booked salary is the payday", after its last line. Docstrings match the new rule.
Context: The working tree already holds uncommitted work for this node; keep it and change only what a criterion
  below still lacks. C4's last case (`previous_payday` on 2026-07-31) has no test yet: add it to `tests/cashflow/test_payday.py`.
  The dashboard uses only salary bookings on or before the estimate date; Monthly and `lights_on.py` use all.
  Both 7-day income rules stay. Next payday searches month offsets -1..2, previous +1..-2, because a payday can be
  booked in a neighbouring month. `payday.py` must not import `monthly.py`. Invented amounts only.
Read: `src/sonar/cashflow/payday.py`, `src/sonar/cashflow/service.py`, `tests/cashflow/test_payday.py`, `tests/cashflow/test_service.py`, `tests/web/test_api_dashboard.py`
Write: `src/sonar/cashflow/payday.py`, `src/sonar/cashflow/monthly.py`, `src/sonar/cashflow/forecast.py`, `src/sonar/cashflow/income.py`, `src/sonar/cashflow/bare_minimum.py`, `src/sonar/cashflow/service.py`, `tests/cashflow/test_payday.py`, `tests/cashflow/test_forecast.py`, `tests/cashflow/test_income.py`, `tests/cashflow/test_bare_minimum.py`, `tests/cashflow/test_service.py`, `tests/web/test_api_dashboard.py`, `SPEC.md`
Test first: month-end case: salary day 1, no bookings, 2026-08-01 is a Saturday, so `previous_payday(2026-07-31, 1)`
  is 2026-07-31, not 2026-07-01.
Done when:
- C1 [cmd] `uv run pytest -q tests/cashflow tests/web/test_api_dashboard.py tests/web/test_api_monthly.py tests/test_architecture.py`
- C2 [review] With salary day 26, today and balance date 2026-12-23, `Salary` credits in cents 2026-09-25 210000,
  10-26 200000, 11-26 190000, 12-18 230000, a Groceries debit 12-20 and a manual Rent on day 5, `test_service.py`
  asserts exactly: payday 2027-01-26, 34 days to payday, window 33 days, due only Rent 2027-01-05, no inflows,
  expected salary 190000, current cycle 2026-12-18 to 2027-01-25, previous cycle ends 2026-12-17, next starts
  2027-01-26, and `load_monthly` period 2026-12-18 to 2027-01-25 with upcoming ending 2027-01-25.
- C3 [review] For the same data `test_api_dashboard.py` asserts payday, days, window and those cycle dates;
  `test_income.py` (expected salary) and `test_bare_minimum.py` (`cycle_income`) each assert 190000.
- C4 [review] Tests, salary day 26 unless said: booked on time (2026-10-26); booked on the weekend-moved payday
  (2026-09-25); late and unbooked (as of 2026-12-26: next 2027-01-26, cycle from 12-25); late and booked 12-28 (as
  of 12-29: cycle from 12-28); booked after the estimate date, ignored by the dashboard; booked 11 days early
  (2026-12-14), ignored; salary day 1 booked 2026-12-22 counts for January;
  salary day 1, no bookings: `previous_payday(2026-07-31, 1)` is 2026-07-31 (2026-08-01 is a Saturday).
- C5 [review] The tolerance rule exists once, in `payday.py`; existing test expectations are unchanged (only the new
  argument is added); `SPEC.md` gains one bullet at its end stating the 10-day rule, the promised-day fallback, the
  estimate-date limit and the kept 7-day rules; no template, CSS or migration changed.
- C6 [cmd] `uv run pytest -q && uv run ruff check . && uv run ruff format --check .`

## Log

### N01 try 1 · 2026-12-23
exec: DONE · 2294 passed; ruff check and format clean
- Shared booked payday boundaries across dashboard forecast, fixed costs and income; appended SPEC amendment.
- Retained both seven-day income rules and unfiltered monthly salary dates; dashboard boundaries ignore bookings after estimate date.
check: PASS 2/2
verify: FAIL C2,C3
- C2 tests/cashflow/test_service.py:1264 - not evidenced: the verify brief does not define 'the regression above' or its figures, so 'all figures' cannot be checked; the early-salary test asserts no bare_minimum, expected_cents, projection or cycle cost amounts - the brief states the regression's figures and each is asserted (API payday/days/window/cycles and the two 190000 asserts are present)
- C3 tests/cashflow/test_payday.py:135 - not evidenced: 'D5's case' is not defined in the verify brief, so its coverage cannot be checked - the brief states the case and a test covers it (the other listed cases are present)

### N01 replan 1 · 2026-12-23
plan: REPLANNED
- cause: C2 and C3 referred to a regression and a D5 case the verifier cannot see; the D5 month-end case (2026-07-31, salary day 1) also has no test
- brief: every figure and case is stated inside its criterion; split service and API/income checks into C2 and C3; keep the working tree, add only the month-end test

### N01 try 1 · 2026-12-23
exec: DONE · 2295 passed; ruff check and format clean
- Added the missing month-end previous_payday regression in tests/cashflow/test_payday.py.
- Kept existing node implementation; the new regression passes with the existing neighbouring-month search.
check: PASS 2/2
verify: PASS
