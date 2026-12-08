# app/services/stock_cli.py
"""`flask opening-stock` (one-off, idempotent per warehouse) and `flask ledger-check`."""

import csv
import uuid

import click
from sqlalchemy import select

from ..extensions import db
from ..models import Product, StockMovement, Warehouse
from .audit import audit
from .stock import Movement, move_stock, run_in_transaction


def load_opening_stock(warehouse_id: uuid.UUID, packs_by_product: dict[uuid.UUID, int]) -> int:
    """Load go-live stock once. Refuses if the warehouse already has opening stock (audit M10)."""
    wh = db.session.get(Warehouse, warehouse_id)
    if wh is None or wh.archived_at is not None:
        raise click.ClickException("Warehouse not found or archived.")

    def work():
        db.session.execute(select(Warehouse).where(Warehouse.id == warehouse_id).with_for_update())
        exists = db.session.execute(
            select(StockMovement.id).where(StockMovement.warehouse_id == warehouse_id, StockMovement.kind == "opening")
        ).first()
        if exists:
            raise click.ClickException(f"{wh.name} already has opening stock. It can only be loaded once.")
        moves = []
        for pid, packs in packs_by_product.items():
            p = db.session.get(Product, pid)
            if p is None or p.archived_at is not None:
                raise click.ClickException(f"Product {pid} not found or archived.")
            if packs < 0:
                raise click.ClickException("Opening packs can't be negative.")
            if packs:
                moves.append(Movement(warehouse_id, pid, packs, "opening", reason="Opening stock"))
        move_stock(moves)
        audit(
            "stock.opening",
            "warehouse",
            warehouse_id,
            {"lines": {str(k): v for k, v in packs_by_product.items()}},
            actor=None,
            role=None,
        )
        return len(moves)

    return run_in_transaction(work, retries=0)


def register_stock_cli(app) -> None:
    @app.cli.command("opening-stock")
    @click.option("--warehouse", "warehouse_id", required=True, type=click.UUID)
    @click.option(
        "--file",
        "path",
        required=True,
        type=click.Path(exists=True, dir_okay=False),
        help="CSV with columns product_id,packs",
    )
    def opening_stock(warehouse_id, path):
        """Load opening stock for one warehouse from a CSV file. Runs once per warehouse."""
        lines: dict[uuid.UUID, int] = {}
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                pid = uuid.UUID(row["product_id"].strip())
                if pid in lines:
                    raise click.ClickException(f"Product {pid} appears twice.")
                lines[pid] = int(row["packs"])
        n = load_opening_stock(warehouse_id, lines)
        click.echo(f"Loaded opening stock: {n} products.")

    @app.cli.command("ledger-check")
    def ledger_check():
        """Compare the ledger with stock balances; alerts Owners and Admins on any difference."""
        from ..jobs.ledger import check_ledger

        diffs = check_ledger()
        if diffs:
            for d in diffs:
                click.echo(f"DIFFERENCE {d}")
            raise SystemExit(1)
        click.echo("Ledger and balances agree.")
