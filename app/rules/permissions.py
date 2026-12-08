# app/rules/permissions.py
"""The permissions matrix as one table: action -> active roles allowed.

"Rule" cells in the guide are checked again by the functions in app/rules/deciders.py.
"""

ALL = frozenset({"admin", "owner", "po", "manager", "pos"})

PERMISSIONS: dict[str, frozenset[str]] = {
    # People and setup
    "people.manage": frozenset({"admin"}),
    "setup.manage": frozenset({"admin"}),
    "setup.read": ALL,
    "expense_types.read": frozenset({"admin", "po", "owner"}),
    "user_changes.decide": frozenset({"owner"}),
    # Orders
    "orders.read": frozenset({"owner", "po", "manager"}),
    "orders.place": frozenset({"po"}),
    "orders.trip": frozenset({"po"}),
    "orders.count": frozenset({"manager"}),
    "orders.decide_mismatch": frozenset({"po", "owner"}),  # owner: shortages at handover
    "drivers.manage": frozenset({"po"}),
    # Stock
    "stock.read": frozenset({"owner", "po", "manager", "pos"}),
    "stock.ledger": frozenset({"owner", "po"}),
    "stock_requests.create": frozenset({"manager"}),
    "stock_requests.read": frozenset({"owner", "po", "manager"}),
    "stock_requests.decide": frozenset({"po"}),
    "spot_checks.run": frozenset({"po"}),
    "spot_checks.read": frozenset({"po", "owner"}),
    # Sales
    "sales.make": frozenset({"pos"}),
    "sales.read": frozenset({"pos", "owner"}),
    "sales.void_decide": frozenset({"po"}),
    "customers.manage": frozenset({"pos"}),
    # Expenses
    "expenses.claim": frozenset({"po"}),
    "expenses.read": frozenset({"po", "owner"}),
    "expenses.decide": frozenset({"owner"}),
    # Files
    "files.upload": frozenset({"po", "manager"}),
    "files.read": ALL - {"admin"},
    # Reports
    "reports.owner": frozenset({"owner"}),
    "reports.stock_differences": frozenset({"owner", "po"}),
    "auth.owner_pin": frozenset({"owner"}),
}

# Roles whose data is limited to the user's own warehouse.
WAREHOUSE_SCOPED = frozenset({"manager", "pos"})


def allowed(action: str, role: str | None) -> bool:
    return role is not None and role in PERMISSIONS[action]
