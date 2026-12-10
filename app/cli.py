# app/cli.py
from datetime import UTC, datetime, timedelta

import click
from flask import current_app

from .auth.hashing import hash_secret
from .extensions import db
from .models import Driver, ExpenseType, Product, User, UserRole, Warehouse
from .phones import normalise_phone


def register_cli(app) -> None:
    @app.cli.command("seed")
    def seed():
        """Load demo data. Development and test only (audit C5)."""
        if not current_app.extensions["kadabu_config"].dev_shortcuts_allowed:
            raise click.ClickException("flask seed only runs when APP_ENV is development or test.")
        if db.session.query(User.id).first() is not None:
            raise click.ClickException("The database already has users; seed only runs on an empty database.")
        load_seed()
        click.echo("Seed data loaded.")

    @app.cli.command("create-admin")
    @click.argument("name")
    @click.argument("phone")
    def create_admin(name: str, phone: str):
        """Add the first Admin on a new database. They set their PIN at their first Admin sign-in."""
        if db.session.query(UserRole.user_id).filter(UserRole.role == "admin").first() is not None:
            raise click.ClickException("An Admin already exists. Add more people from the app.")
        try:
            number = normalise_phone(phone)
        except Exception as e:  # noqa: BLE001
            raise click.ClickException(f"Phone number not recognised: {e}") from e
        if db.session.query(User.id).filter(User.phone == number).first() is not None:
            raise click.ClickException("Someone already uses this phone number.")
        u = User(name=name.strip(), phone=number, joined_at=datetime.now(UTC))
        u.role_rows = [UserRole(role="admin")]
        db.session.add(u)
        db.session.commit()
        click.echo(f"Admin {u.name} added. Sign in with Admin sign-in: leave the PIN empty the first time.")

    from .services.stock_cli import register_stock_cli

    register_stock_cli(app)


SEED_PEOPLE = [
    ("Alhaji Umar Bello", "0803 000 1002", ["owner"], None),
    ("Musa Abdullahi", "0803 000 1003", ["admin", "po"], None),
    ("Abdullahi Garba", "0803 000 1012", ["po"], None),
    ("Hauwa Bukar", "0803 000 1006", ["manager"], "Maiduguri"),
    ("Babagana Modu", "0803 000 1008", ["manager"], "Maiduguri"),
    ("Sani Danjuma", "0803 000 1007", ["manager"], "Kaduna"),
    ("Fatima Garba", "0803 000 1009", ["manager"], "Kaduna"),  # not yet joined, invite KD7Q2M
    ("Aisha Lawan", "0803 000 1010", ["pos"], "Maiduguri"),
    ("Grace Audu", "0803 000 1011", ["pos"], "Kaduna"),
]
SEED_PRODUCTS = [
    ("Malt drink 33cl · 24-pack", 12_500),
    ("Soft drink 35cl · 12-pack", 6_800),
    ("Energy drink 50cl · 24-pack", 14_000),
    ("Bottled water 75cl · 12-pack", 3_200),
]


def load_seed() -> dict:
    now = datetime.now(UTC)
    whs = {
        "Maiduguri": Warehouse(name="Maiduguri Warehouse", state="Borno", city="Maiduguri"),
        "Kaduna": Warehouse(name="Kaduna Warehouse", state="Kaduna", city="Kaduna"),
    }
    db.session.add_all(whs.values())
    db.session.flush()
    users = {}
    for name, phone, roles, wh in SEED_PEOPLE:
        u = User(name=name, phone=normalise_phone(phone), warehouse_id=whs[wh].id if wh else None)
        if name == "Fatima Garba":
            u.invite_code_hash = hash_secret("KD7Q2M")
            u.invite_expires = now + timedelta(days=7)
        else:
            u.joined_at = now
        if "admin" in roles:
            u.pin_hash = hash_secret("1234")
        u.role_rows = [UserRole(role=r) for r in roles]
        db.session.add(u)
        users[name] = u
    for name, price in SEED_PRODUCTS:
        db.session.add(Product(name=name, price_naira=price))
    for name in ["Fuel", "Loading", "Tolls", "Offloading"]:  # drivers are paid outside the app
        db.session.add(ExpenseType(name=name))
    db.session.add(Driver(name="Yusuf Bello", phone=normalise_phone("0803 000 1005")))
    db.session.add(Driver(name="Ibrahim Musa", phone=normalise_phone("0803 000 1013")))
    db.session.commit()
    return {"warehouses": whs, "users": users}
