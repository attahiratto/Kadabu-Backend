# tests/test_phase1_foundation.py
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.config import Config, ConfigError
from app.extensions import db
from app.models import Driver, Order, OrderItem, Product, StockLevel, StockMovement, User, Warehouse
from app.phones import PhoneError, normalise_phone

PROD_OK = {
    "APP_ENV": "production",
    "DATABASE_URL": "postgresql+psycopg://x@y/z",
    "SECRET_KEY": "x" * 40,
    "REDIS_URL": "redis://r:6379/0",
    "APP_ORIGIN": "https://app.kadabu.ng",
    "SMS_PROVIDER": "termii",
    "STORAGE_BACKEND": "s3",
    "STORAGE_BUCKET": "kadabu-photos",
    "STORAGE_KEY": "key",
    "STORAGE_SECRET": "secret",
    "OTP_DEV_CODE": "",
}


# ---- Config guards (audit C5) ----


def test_production_config_passes_when_complete():
    Config(PROD_OK).validate()


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"OTP_DEV_CODE": "123456"}, "OTP_DEV_CODE"),
        ({"SMS_PROVIDER": "console"}, "SMS_PROVIDER"),
        ({"SECRET_KEY": "short"}, "SECRET_KEY"),
        ({"REDIS_URL": ""}, "REDIS_URL"),
        ({"APP_ORIGIN": "http://app.kadabu.ng"}, "https"),
        ({"RATELIMIT_DISABLED": "1"}, "rate limits"),
        ({"STORAGE_BACKEND": "memory"}, "STORAGE_BACKEND"),
        ({"VAPID_PRIVATE_KEY": "abc"}, "VAPID"),
        ({"VAPID_PUBLIC_KEY": "a", "VAPID_PRIVATE_KEY": "b", "VAPID_SUBJECT": "ops@x"}, "VAPID_SUBJECT"),
    ],
)
def test_production_refuses_unsafe_config(change, problem):
    with pytest.raises(ConfigError, match=problem):
        Config({**PROD_OK, **change}).validate()


def test_staging_also_refuses_dev_code():
    with pytest.raises(ConfigError, match="OTP_DEV_CODE"):
        Config({**PROD_OK, "APP_ENV": "staging", "OTP_DEV_CODE": "123456"}).validate()


def test_seed_refuses_outside_development(app):
    runner = app.test_cli_runner()
    cfg = app.extensions["kadabu_config"]
    old = cfg.APP_ENV
    cfg.APP_ENV = "production"
    try:
        result = runner.invoke(args=["seed"])
    finally:
        cfg.APP_ENV = old
    assert result.exit_code != 0
    assert "only runs" in result.output
    assert db.session.query(User).count() == 0


def test_seed_runs_once(app):
    runner = app.test_cli_runner()
    assert runner.invoke(args=["seed"]).exit_code == 0
    second = runner.invoke(args=["seed"])
    assert second.exit_code != 0 and "already has users" in second.output


# ---- Health, errors, headers ----


def test_health_reports_database(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json["checks"]["database"] == "ok"


def test_unknown_route_uses_json_error_format(client):
    r = client.get("/api/v1/nope")
    assert r.status_code == 404
    assert r.json == {"error": {"code": "NOT_FOUND", "message": r.json["error"]["message"], "details": {}}}


def test_request_id_and_security_headers(client):
    r = client.get("/health", headers={"X-Request-ID": "abcdef12-3456"})
    assert r.headers["X-Request-ID"] == "abcdef12-3456"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Cache-Control"] == "no-store"
    bad = client.get("/health", headers={"X-Request-ID": "<script>"})
    assert bad.headers["X-Request-ID"] != "<script>"


def test_cross_site_post_refused(client):
    r = client.post("/api/v1/anything", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_form_post_refused(client):
    r = client.post("/api/v1/anything", data="a=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415


# ---- Phones ----


@pytest.mark.parametrize(
    "raw", ["0803 000 1002", "08030001002", "2348030001002", "+234 803 000 1002", "00234-803-000-1002"]
)
def test_phone_normalised_to_e164(raw):
    assert normalise_phone(raw) == "+2348030001002"


@pytest.mark.parametrize("raw", ["", "1234", "0603 000 1002", "+234123", "abc"])
def test_bad_phone_rejected(raw):
    with pytest.raises(PhoneError):
        normalise_phone(raw)


# ---- Schema guards ----


def _wh_product_user():
    wh = Warehouse(name="W", state="S", city="C")
    p = Product(name="P", price_naira=100)
    u = User(name="U", phone="+2348030000001")
    d = Driver(name="D", phone="+2348030000002")
    db.session.add_all([wh, p, u, d])
    db.session.flush()
    return wh, p, u, d


def test_append_only_ledger_blocks_update_and_delete():
    wh, p, u, d = _wh_product_user()
    db.session.add(StockMovement(warehouse_id=wh.id, product_id=p.id, delta=5, kind="opening"))
    db.session.commit()
    for sql in ["UPDATE stock_movements SET delta = 50", "DELETE FROM stock_movements", "TRUNCATE stock_movements"]:
        with pytest.raises(DBAPIError, match="append-only"):
            db.session.execute(text(sql))
        db.session.rollback()


def test_stock_cannot_go_negative_in_database():
    wh, p, u, d = _wh_product_user()
    db.session.add(StockLevel(warehouse_id=wh.id, product_id=p.id, packs=-1))
    with pytest.raises(IntegrityError, match="stock_levels_nonneg"):
        db.session.commit()


def test_order_counter_cannot_be_placer():
    wh, p, u, d = _wh_product_user()
    db.session.add(Order(number="KDB-0001", warehouse_id=wh.id, driver_id=d.id, placed_by=u.id, counter_id=u.id))
    with pytest.raises(IntegrityError, match="orders_counter_not_placer"):
        db.session.commit()


def test_order_received_only_once_in_ledger():
    wh, p, u, d = _wh_product_user()
    o = Order(number="KDB-0001", warehouse_id=wh.id, driver_id=d.id, placed_by=u.id)
    db.session.add(o)
    db.session.flush()
    db.session.add(StockMovement(warehouse_id=wh.id, product_id=p.id, delta=5, kind="delivery", order_id=o.id))
    db.session.flush()
    db.session.add(StockMovement(warehouse_id=wh.id, product_id=p.id, delta=5, kind="delivery", order_id=o.id))
    with pytest.raises(IntegrityError, match="sm_one_delivery_per_order_product"):
        db.session.commit()


def test_ledger_row_must_carry_its_link():
    wh, p, u, d = _wh_product_user()
    db.session.add(StockMovement(warehouse_id=wh.id, product_id=p.id, delta=-5, kind="sale"))  # no sale_id
    with pytest.raises(IntegrityError, match="sm_kind_links"):
        db.session.commit()


def test_counted_cannot_exceed_handed():
    wh, p, u, d = _wh_product_user()
    o = Order(number="KDB-0001", warehouse_id=wh.id, driver_id=d.id, placed_by=u.id)
    db.session.add(o)
    db.session.flush()
    db.session.add(OrderItem(order_id=o.id, product_id=p.id, qty_ordered=10, qty_handed=8, qty_counted=9))
    with pytest.raises(IntegrityError, match="oi_counted_range"):
        db.session.commit()


def test_one_active_user_per_phone():
    db.session.add_all([User(name="A", phone="+2348030000001"), User(name="B", phone="+2348030000001")])
    with pytest.raises(IntegrityError, match="users_phone_active"):
        db.session.commit()


def test_sequences_exist():
    assert db.session.execute(text("SELECT nextval('sale_number_seq')")).scalar() == 1001
    assert db.session.execute(text("SELECT nextval('order_number_seq')")).scalar() == 1
