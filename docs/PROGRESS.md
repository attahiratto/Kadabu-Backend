# Progress

| Phase | State | Tests |
| --- | --- | --- |
| 1 Foundation | Done | `tests/test_phase1_foundation.py` (33) |
| 2 Sign-in, sessions, people, setup | Done | `tests/test_phase2_signin.py` (47) |
| 3 Stock ledger | Done | `tests/test_phase3_stock.py` (27), `scripts/load_stock.py` |
| 4 Orders and mismatches | Done | `tests/test_phase4_orders.py` (28), photo uploads in `app/services/files.py` |
| 5 Stock requests and spot checks | Done | `tests/test_phase5_stock_requests.py` (20), report in `app/services/reports.py` |
| 6 Point of sale and expenses | Done | `tests/test_phase6_sales_expenses.py` (28), `scripts/load_sales.py`, migration 0003 |
| 7 Notifications, push and reports | Done | `tests/test_phase7_notifications.py` (13), `app/push.py`, `app/jobs/push.py` |
| 8 Connect the app and go live | App connected; go-live blocked on SMS provider | `tests/test_phase8_app_state.py` (7), `docs/GO_LIVE.md` |

Organisation level added after phase 3 (`tests/test_organisations.py`, 6 tests). New top-level tables in later phases need `organisation_id = org_fk()`.

Files later phases build on: `app/models/`, `app/rules/`, `app/services/stock.py`, `app/auth/`,
`app/services/notifications.py`, `app/services/audit.py`, `app/schemas/base.py`.
