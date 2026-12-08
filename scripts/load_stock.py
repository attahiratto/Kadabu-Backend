# scripts/load_stock.py
"""Load check from the guide: 20 POS sales a second for one minute, then verify final stock.

Runs the same transaction a sale will run (sale row, items, ledger rows, balance update)
against the database in DATABASE_URL. Use a throwaway database: it loads seed data.

    APP_ENV=development DATABASE_URL=... python scripts/load_stock.py --rate 20 --seconds 60
"""

import argparse
import os
import random
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, text  # noqa: E402

from app import create_app  # noqa: E402
from app.errors import ApiError  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Product, Sale, SaleItem, StockLevel, User, Warehouse  # noqa: E402
from app.services.stock import Movement, ledger_differences, move_stock, run_in_transaction  # noqa: E402

OPENING = 2_000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    app = create_app()
    with app.app_context():
        if db.session.query(User.id).first() is None:
            from app.cli import load_seed

            load_seed()
        wh = db.session.execute(select(Warehouse).order_by(Warehouse.name)).scalars().first()
        seller = db.session.execute(select(User).order_by(User.name)).scalars().first()
        products = db.session.execute(select(Product)).scalars().all()
        prices = {p.id: p.price_naira for p in products}
        start = {p.id: (db.session.get(StockLevel, (wh.id, p.id)) or StockLevel(packs=0)).packs for p in products}
        if min(start.values()) == 0:
            move_stock([Movement(wh.id, p.id, OPENING, "opening") for p in products if start[p.id] == 0])
            db.session.commit()
            start = {p: (v or OPENING) for p, v in start.items()}
        wh_id, seller_id = wh.id, seller.id

    latencies, outcomes, lock = [], {"ok": 0}, threading.Lock()
    sold = dict.fromkeys(prices, 0)

    def one_sale():
        lines = dict(random.sample(sorted(prices.items()), k=random.randint(1, len(prices))))
        lines = {p: random.randint(1, 3) for p in lines}
        t0 = time.perf_counter()
        with app.app_context():

            def work():
                n = db.session.execute(text("SELECT nextval('sale_number_seq')")).scalar_one()
                total = sum(prices[p] * q for p, q in lines.items())
                s = Sale(
                    number=f"S-{n}",
                    warehouse_id=wh_id,
                    sold_by=seller_id,
                    total_naira=total,
                    paid_naira=total,
                    pay_mode="full",
                )
                db.session.add(s)
                db.session.flush()
                db.session.add_all(
                    SaleItem(sale_id=s.id, product_id=p, qty=q, price_naira=prices[p]) for p, q in lines.items()
                )
                move_stock([Movement(wh_id, p, -q, "sale", links={"sale_id": s.id}) for p, q in lines.items()])

            try:
                run_in_transaction(work)
                result = "ok"
            except ApiError as e:
                result = e.code
            except Exception as e:  # noqa: BLE001
                result = type(e).__name__
            finally:
                db.session.remove()
        ms = (time.perf_counter() - t0) * 1000
        with lock:
            latencies.append(ms)
            outcomes[result] = outcomes.get(result, 0) + 1
            if result == "ok":
                for p, q in lines.items():
                    sold[p] += q

    total = args.rate * args.seconds
    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for i in range(total):
            target = t_start + i / args.rate
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one_sale)
    elapsed = time.perf_counter() - t_start

    with app.app_context():
        db.session.expire_all()
        final = {p: db.session.get(StockLevel, (wh_id, p)).packs for p in prices}
        expected = {p: start[p] - sold[p] for p in prices}
        diffs = ledger_differences()

    latencies.sort()
    print(f"sales attempted: {total} in {elapsed:.1f}s ({total / elapsed:.1f}/s)")
    print(f"outcomes: {outcomes}")
    print(
        f"latency ms: p50={statistics.median(latencies):.1f} "
        f"p95={latencies[int(len(latencies) * 0.95) - 1]:.1f} max={latencies[-1]:.1f}"
    )
    print(f"final stock matches sales: {final == expected}")
    print(f"ledger differences: {len(diffs)}")
    return 0 if final == expected and not diffs and outcomes.get("ok") == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
