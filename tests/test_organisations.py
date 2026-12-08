# tests/test_organisations.py
"""Organisations sit above everything; today Kadabu is the only one."""

import pytest
from sqlalchemy import inspect, select

from app.extensions import db
from app.models import ExpenseType, Organisation, Product, User, UserRole, Warehouse
from app.tenancy import NoOrganisationContext
from tests.conftest import ORIGIN, admin_sign_in, sign_in

API = "/api/v1"
OWNER, MUSA, HAUWA = "+2348030001002", "+2348030001003", "+2348030001006"
TOP_LEVEL = (
    "users",
    "audit_log",
    "warehouses",
    "products",
    "expense_types",
    "drivers",
    "orders",
    "stock_requests",
    "spot_checks",
    "customers",
    "sales",
    "expense_claims",
)


def kadabu():
    return db.session.execute(select(Organisation).where(Organisation.slug == "kadabu")).scalar_one()


def other_org():
    """A second organisation, only to prove records stay apart. The app never creates one."""
    org = Organisation(name="Other Business", slug="other")
    db.session.add(org)
    db.session.flush()
    wh = Warehouse(organisation_id=org.id, name="Other WH", state="Kano", city="Kano")
    p = Product(organisation_id=org.id, name="Other product", price_naira=100)
    et = ExpenseType(organisation_id=org.id, name="Fuel")
    db.session.add_all([wh, p, et])
    db.session.flush()
    u = User(organisation_id=org.id, name="Other Person", phone="+2348031110000", warehouse_id=wh.id)
    u.role_rows = [UserRole(role="manager")]
    db.session.add(u)
    db.session.commit()
    return org, wh, p, u


def test_kadabu_is_the_only_organisation(seeded):
    orgs = db.session.execute(select(Organisation)).scalars().all()
    assert [(o.name, o.slug) for o in orgs] == [("Kadabu", "kadabu")]


def test_every_top_level_table_requires_an_organisation(app):
    insp = inspect(db.engine)
    for table in TOP_LEVEL:
        col = next(c for c in insp.get_columns(table) if c["name"] == "organisation_id")
        assert col["nullable"] is False, table
        fks = [fk for fk in insp.get_foreign_keys(table) if fk["constrained_columns"] == ["organisation_id"]]
        assert fks and fks[0]["referred_table"] == "organisations", table


def test_seeded_and_new_records_belong_to_kadabu(app, seeded):
    org = kadabu()
    assert {u.organisation_id for u in db.session.execute(select(User)).scalars()} == {org.id}
    c = admin_sign_in(app, MUSA)
    wh = c.post(
        f"{API}/warehouses", json={"name": "Kano Warehouse", "state": "Kano", "city": "Kano"}, headers=ORIGIN
    ).json
    assert db.session.get(Warehouse, wh["id"]).organisation_id == org.id
    me = c.get(f"{API}/me").json
    assert me["user"]["organisation"]["name"] == "Kadabu"


def test_records_of_another_organisation_stay_invisible(app, seeded):
    _, wh, p, u = other_org()
    admin = admin_sign_in(app, MUSA)
    assert all(x["id"] != str(wh.id) for x in admin.get(f"{API}/warehouses").json["items"])
    assert all(x["id"] != str(p.id) for x in admin.get(f"{API}/products").json["items"])
    assert all(x["id"] != str(u.id) for x in admin.get(f"{API}/users").json["items"])
    assert admin.patch(f"{API}/products/{p.id}", json={"priceNaira": 1}, headers=ORIGIN).status_code == 404
    assert admin.patch(f"{API}/users/{u.id}", json={"name": "X"}, headers=ORIGIN).status_code == 404
    hauwa_id = db.session.execute(select(User.id).where(User.phone == HAUWA)).scalar_one()
    r = admin.patch(f"{API}/users/{hauwa_id}", json={"warehouseId": str(wh.id)}, headers=ORIGIN)
    assert r.status_code == 400  # can't assign a Kadabu manager to another organisation's warehouse
    stock = sign_in(app, OWNER).get(f"{API}/stock").json["warehouses"]
    assert str(wh.id) not in {w["id"] for w in stock}


def test_names_are_unique_per_organisation(app, seeded):
    other_org()  # already has an expense type called "Fuel", as Kadabu does
    names = db.session.execute(select(ExpenseType.name).where(ExpenseType.name == "Fuel")).scalars().all()
    assert len(names) == 2


def test_saving_without_organisation_fails_once_there_are_two(app, seeded):
    other_org()
    db.session.add(Warehouse(name="No org", state="S", city="C"))
    with pytest.raises(NoOrganisationContext):
        db.session.commit()
    db.session.rollback()
