# scripts/load_sales.py
"""Load check for phase 6: POS sales through the real API (POST /sales), then verify stock.

Every request goes through the full Flask stack: session cookie, permission check, validation,
clientRef, prices, payment rules, stock lock, ledger rows and the Owner notification.
Use a throwaway database: it loads seed data and opening stock if they are missing.
All sales come from one POS session, so the per-person limit (120 requests a minute) is
switched off for this run; it stays on in production.

    APP_ENV=development DATABASE_URL=... python scripts/load_sales.py --rate 20 --seconds 60
"""

import argparse
import os
import random
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app import create_app  # noqa: E402
from app.auth.sessions import start_session  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Product, StockLevel, StockMovement, User, UserRole  # noqa: E402
from app.services.stock import Movement, ledger_differences, move_stock  # noqa: E402

OPENING = 5_000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    app = create_app({"RATELIMIT_ENABLED": False})
    with app.app_context():
        if db.session.query(User.id).first() is None:
            from app.cli import load_seed

            load_seed()
        seller = (
            db.session.execute(
                select(User)
                .join(UserRole)
                .where(UserRole.role == "pos", User.removed_at.is_(None), User.warehouse_id.is_not(None))
                .order_by(User.name)
            )
            .scalars()
            .first()
        )
        wh_id = seller.warehouse_id
        products = db.session.execute(select(Product).where(Product.archived_at.is_(None))).scalars().all()
        prices = {p.id: p.price_naira for p in products}
        start = {p: (db.session.get(StockLevel, (wh_id, p)) or StockLevel(packs=0)).packs for p in prices}
        has_opening = set(
            db.session.execute(
                select(StockMovement.product_id).where(
                    StockMovement.warehouse_id == wh_id, StockMovement.kind == "opening"
                )
            ).scalars()
        )
        top_up = [Movement(wh_id, p, OPENING, "opening") for p in prices if p not in has_opening]
        if top_up:
            move_stock(top_up)
            db.session.commit()
            start = {p: start[p] + (OPENING if p not in has_opening else 0) for p in prices}
        _, token = start_session(seller, "pos")
        db.session.commit()
        cookie, origin = app.config["SESSION_COOKIE_NAME"], app.config["APP_ORIGIN"]
        print(f"selling as {seller.name} from their warehouse")

    local = threading.local()
    latencies, outcomes, lock = [], {}, threading.Lock()
    sold = dict.fromkeys(prices, 0)

    def client():
        if not hasattr(local, "c"):
            local.c = app.test_client()
            local.c.set_cookie(cookie, token)
        return local.c

    def one_sale():
        lines = {p: random.randint(1, 3) for p in random.sample(sorted(prices), k=random.randint(1, len(prices)))}
        total = sum(prices[p] * q for p, q in lines.items())
        body = {
            "clientRef": f"load-{uuid.uuid4().hex}",
            "items": [{"productId": str(p), "qty": q} for p, q in lines.items()],
            "payMode": "full",
            "payment": {"amount": total, "method": "cash"},
        }
        t0 = time.perf_counter()
        r = client().post("/api/v1/sales", json=body, headers={"Origin": origin})
        ms = (time.perf_counter() - t0) * 1000
        result = "ok" if r.status_code == 201 else (r.json or {}).get("error", {}).get("code", str(r.status_code))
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
            delay = t_start + i / args.rate - time.perf_counter()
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
