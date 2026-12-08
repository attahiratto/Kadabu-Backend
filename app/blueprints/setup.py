# app/blueprints/setup.py
"""Warehouses, products and expense types. Admin manages; delete means archive."""

from flask import Blueprint, g, jsonify
from sqlalchemy import func, select

from ..auth.middleware import requires
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import ExpenseType, Order, Product, StockLevel, User, UserRole, Warehouse
from ..schemas.base import Naira, Name, Strict, parse
from ..services.audit import audit

bp = Blueprint("setup", __name__)
OPEN_ORDER_STATUSES = ("assigned", "invoiced", "in_transit", "delivered", "review")


def _get(model, obj_id, lock=False):
    q = select(model).where(
        model.id == obj_id, model.organisation_id == g.user.organisation_id, model.archived_at.is_(None)
    )
    if lock:
        q = q.with_for_update()
    obj = db.session.execute(q).scalar_one_or_none()
    if obj is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return obj


# ---- Warehouses ----


class WarehouseIn(Strict):
    name: Name
    state: Name
    city: Name


class WarehousePatch(Strict):
    name: Name | None = None
    state: Name | None = None
    city: Name | None = None


def wh_out(w):
    return {"id": str(w.id), "name": w.name, "state": w.state, "city": w.city}


@bp.get("/warehouses")
@requires("setup.read")
def list_warehouses():
    rows = db.session.execute(
        select(Warehouse)
        .where(Warehouse.organisation_id == g.user.organisation_id, Warehouse.archived_at.is_(None))
        .order_by(Warehouse.name)
    )
    return jsonify({"items": [wh_out(w) for w in rows.scalars()]})


@bp.post("/warehouses")
@requires("setup.manage")
def create_warehouse():
    body = parse(WarehouseIn)
    w = Warehouse(**body.model_dump())
    db.session.add(w)
    db.session.flush()
    audit("warehouse.create", "warehouse", w.id, body.model_dump())
    db.session.commit()
    return jsonify(wh_out(w)), 201


@bp.patch("/warehouses/<uuid:wid>")
@requires("setup.manage")
def patch_warehouse(wid):
    body = parse(WarehousePatch)
    w = _get(Warehouse, wid, lock=True)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    for k, v in changes.items():
        setattr(w, k, v)
    audit("warehouse.update", "warehouse", w.id, changes)
    db.session.commit()
    return jsonify(wh_out(w))


@bp.delete("/warehouses/<uuid:wid>")
@requires("setup.manage")
def archive_warehouse(wid):
    w = _get(Warehouse, wid, lock=True)
    stock = db.session.execute(
        select(func.coalesce(func.sum(StockLevel.packs), 0)).where(StockLevel.warehouse_id == wid)
    ).scalar_one()
    moving = db.session.execute(
        select(func.count()).select_from(Order).where(Order.warehouse_id == wid, Order.status.in_(OPEN_ORDER_STATUSES))
    ).scalar_one()
    staff = db.session.execute(
        select(func.count())
        .select_from(User)
        .join(UserRole)
        .where(User.warehouse_id == wid, User.removed_at.is_(None), UserRole.role.in_(("manager", "pos")))
    ).scalar_one()
    if stock or moving or staff:
        raise ApiError(
            409,
            "IN_USE",
            "This warehouse still has stock, moving orders or staff.",
            {"packs": stock, "openOrders": moving, "staff": staff},
        )
    w.archived_at = now()
    audit("warehouse.archive", "warehouse", w.id)
    db.session.commit()
    return jsonify({"ok": True})


# ---- Products ----


class ProductIn(Strict):
    name: Name
    priceNaira: Naira


class ProductPatch(Strict):
    name: Name | None = None
    priceNaira: Naira | None = None


def product_out(p):
    return {"id": str(p.id), "name": p.name, "priceNaira": p.price_naira}


@bp.get("/products")
@requires("setup.read")
def list_products():
    rows = db.session.execute(
        select(Product)
        .where(Product.organisation_id == g.user.organisation_id, Product.archived_at.is_(None))
        .order_by(Product.name)
    )
    return jsonify({"items": [product_out(p) for p in rows.scalars()]})


@bp.post("/products")
@requires("setup.manage")
def create_product():
    body = parse(ProductIn)
    p = Product(name=body.name, price_naira=body.priceNaira)
    db.session.add(p)
    db.session.flush()
    audit("product.create", "product", p.id, {"name": p.name, "price_naira": p.price_naira})
    db.session.commit()
    return jsonify(product_out(p)), 201


@bp.patch("/products/<uuid:pid>")
@requires("setup.manage")
def patch_product(pid):
    body = parse(ProductPatch)
    p = _get(Product, pid, lock=True)
    changes = {}
    if body.name is not None:
        p.name = changes["name"] = body.name
    if body.priceNaira is not None and body.priceNaira != p.price_naira:
        changes["price_naira"] = {"from": p.price_naira, "to": body.priceNaira}
        p.price_naira = body.priceNaira
    audit("product.update", "product", p.id, changes)
    db.session.commit()
    return jsonify(product_out(p))


@bp.delete("/products/<uuid:pid>")
@requires("setup.manage")
def archive_product(pid):
    p = _get(Product, pid, lock=True)
    stock = db.session.execute(
        select(func.coalesce(func.sum(StockLevel.packs), 0)).where(StockLevel.product_id == pid)
    ).scalar_one()
    if stock:
        raise ApiError(409, "IN_USE", "This product still has stock.", {"packs": stock})
    p.archived_at = now()
    audit("product.archive", "product", p.id)
    db.session.commit()
    return jsonify({"ok": True})


# ---- Expense types ----


class ExpenseTypeIn(Strict):
    name: Name


def et_out(t):
    return {"id": str(t.id), "name": t.name}


@bp.get("/expense-types")
@requires("expense_types.read")
def list_expense_types():
    rows = db.session.execute(
        select(ExpenseType)
        .where(ExpenseType.organisation_id == g.user.organisation_id, ExpenseType.archived_at.is_(None))
        .order_by(ExpenseType.name)
    )
    return jsonify({"items": [et_out(t) for t in rows.scalars()]})


def _name_free(name, except_id=None):
    q = select(ExpenseType.id).where(
        ExpenseType.organisation_id == g.user.organisation_id, func.lower(ExpenseType.name) == name.lower()
    )
    if except_id:
        q = q.where(ExpenseType.id != except_id)
    if db.session.execute(q).first():
        raise ApiError(409, "NAME_TAKEN", "An expense type with this name already exists.")


@bp.post("/expense-types")
@requires("setup.manage")
def create_expense_type():
    body = parse(ExpenseTypeIn)
    _name_free(body.name)
    t = ExpenseType(name=body.name)
    db.session.add(t)
    db.session.flush()
    audit("expense_type.create", "expense_type", t.id, {"name": t.name})
    db.session.commit()
    return jsonify(et_out(t)), 201


@bp.patch("/expense-types/<uuid:tid>")
@requires("setup.manage")
def rename_expense_type(tid):
    body = parse(ExpenseTypeIn)
    t = _get(ExpenseType, tid, lock=True)
    _name_free(body.name, tid)
    t.name = body.name
    audit("expense_type.rename", "expense_type", t.id, {"name": t.name})
    db.session.commit()
    return jsonify(et_out(t))


@bp.delete("/expense-types/<uuid:tid>")
@requires("setup.manage")
def archive_expense_type(tid):
    t = _get(ExpenseType, tid, lock=True)
    t.archived_at = now()
    audit("expense_type.archive", "expense_type", t.id)
    db.session.commit()
    return jsonify({"ok": True})
