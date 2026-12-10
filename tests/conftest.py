# tests/conftest.py
"""Test app against a real Postgres database, migrated once, emptied before each test."""

import os

import pytest
from sqlalchemy import text

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://kadabu:kadabu@localhost:5432/kadabu_test")
os.environ.update(
    {
        "APP_ENV": "test",
        "DATABASE_URL": TEST_DB,
        "SECRET_KEY": "test-secret-key-test-secret-key-0000",
        "OTP_DEV_CODE": "",
        "APP_ORIGIN": "https://app.test",
        "SIGNIN_CHANNEL": "sms",  # most tests use texted codes; tests/test_whatsapp_signin.py switches
        "WHATSAPP_APP_SECRET": "test-whatsapp-app-secret",
        "WHATSAPP_VERIFY_TOKEN": "test-whatsapp-verify-token",
    }
)
os.environ.pop("DATABASE_MIGRATE_URL", None)
os.environ.pop("REDIS_URL", None)

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402


@pytest.fixture(scope="session")
def app():
    app = create_app()
    with app.app_context():
        from flask_migrate import downgrade, upgrade

        db.session.execute(text("SELECT 1"))
        db.session.remove()
        downgrade(revision="base")
        upgrade()
    yield app


def _empty_all_tables():
    # Keep `organisations`: the migration created Kadabu, the one organisation.
    tables = [t.name for t in reversed(db.metadata.sorted_tables) if t.name != "organisations"]
    # Test-only: replica mode skips the append-only triggers so tables can be emptied.
    with db.engine.begin() as conn:
        conn.execute(text("SET session_replication_role = replica"))
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        conn.execute(text("SET session_replication_role = origin"))
        conn.execute(text("DELETE FROM organisations WHERE slug <> 'kadabu'"))
        for seq, start in [("order_number_seq", 1), ("stock_request_number_seq", 1), ("sale_number_seq", 1001)]:
            conn.execute(text(f"ALTER SEQUENCE {seq} RESTART WITH {start}"))


@pytest.fixture(autouse=True)
def ctx(app):
    with app.app_context():
        _empty_all_tables()
        limiter.reset()
        app.extensions["sms_outbox"] = []
        yield
        db.session.remove()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def seeded(app):
    from app.cli import load_seed

    return load_seed()


# ---- Sign-in helpers ----
import re  # noqa: E402

ORIGIN = {"Origin": "https://app.test"}


def last_code(app, phone):
    for to, text_ in reversed(app.extensions["sms_outbox"]):
        if to == phone:
            m = re.search(r"code is (\d{6})", text_)
            if m:
                return m.group(1)
    return None


def sign_in(app, phone, role=None):
    """A fresh client signed in by SMS code; optionally switch to a role."""
    c = app.test_client()
    r = c.post("/api/v1/auth/otp/send", json={"phone": phone}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    r = c.post("/api/v1/auth/otp/verify", json={"phone": phone, "code": last_code(app, phone)}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    if role and r.json["activeRole"] != role:
        r = c.post("/api/v1/auth/role", json={"role": role}, headers=ORIGIN)
        assert r.status_code == 200, r.json
    return c


def admin_sign_in(app, phone, pin="1234"):
    c = app.test_client()
    r = c.post("/api/v1/auth/admin/pin", json={"phone": phone, "pin": pin}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    r = c.post("/api/v1/auth/otp/verify", json={"phone": phone, "code": last_code(app, phone)}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    assert r.json["activeRole"] == "admin"
    return c
