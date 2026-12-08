# Progress

| Phase | State | Tests |
| --- | --- | --- |
| 1 Foundation | Done | `tests/test_phase1_foundation.py` (33) |
| 2 Sign-in, sessions, people, setup | Done | `tests/test_phase2_signin.py` (47) |
| 3 Stock ledger | Done | `tests/test_phase3_stock.py` (27), `scripts/load_stock.py` |
| 4 Orders and mismatches | Not started | — |
| 5 Stock requests and spot checks | Not started | — |
| 6 Point of sale and expenses | Not started | — |
| 7 Notifications, push and reports | Not started | — |
| 8 Connect the app and go live | Not started | — |

Files later phases build on: `app/models/`, `app/rules/`, `app/services/stock.py`, `app/auth/`,
`app/services/notifications.py`, `app/services/audit.py`, `app/schemas/base.py`.
