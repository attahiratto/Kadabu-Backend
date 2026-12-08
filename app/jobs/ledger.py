# app/jobs/ledger.py
"""Nightly job: ledger and balances must agree. Alerts Admins and Owners on any difference."""

from sqlalchemy import text

from app.extensions import db


def check_ledger() -> list[dict]:
    from app.services.notifications import active_users_with_role, notify
    from app.services.stock import ledger_differences

    db.session.rollback()
    db.session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    diffs = ledger_differences()
    db.session.rollback()
    if diffs:
        recipients = active_users_with_role("owner") + active_users_with_role("admin")
        notify(
            recipients,
            "alert",
            f"Stock check found {len(diffs)} difference(s) between ledger and balances.",
            actor_id=None,
        )
        db.session.commit()
    return diffs


def nightly_ledger_check() -> int:
    """RQ entry point (schedule daily, e.g. with the host's cron: `flask ledger-check`)."""
    from app.jobs.sms import _get_app

    with _get_app().app_context():
        return len(check_ledger())
