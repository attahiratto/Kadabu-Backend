# app/jobs/sms.py
"""RQ task: deliver one SMS. Runs in the worker with its own app context."""

_app = None


def _get_app():
    global _app
    if _app is None:
        from app import create_app

        _app = create_app()
    return _app


def deliver(phone: str, text: str) -> None:
    from app.sms import deliver as _deliver

    app = _get_app()
    with app.app_context():
        _deliver(phone, text, app.config["SMS_PROVIDER"], app.config["APP_ENV"])
