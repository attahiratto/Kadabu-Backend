# Kadabu Central Log — Backend Build Guide (v2)

Dec 8, 2026 · @Faiz · Revised after the production-readiness audit

## What changed in v2

This version folds in the fixes from the production-readiness audit. Phases 1–3 are already
built this way in the repository (branch `claude/project-thread-aif8yw`); phases 4–8 should follow
this version. Items marked **(confirmed)** are business rules from the audit that Faiz confirmed on 8 Dec 2026.

| Area | Change | Audit |
| --- | --- | --- |
| Sign-in codes | 6 digits, not 4. Only the newest code works. At most 10 wrong codes per phone per day, then a 24-hour lock and an alert to Admins. | C1 |
| Separation of duties | The counter can never be the PO who placed the order or recorded the handover. A mismatch decider is never the counter. | C2 |
| Shortage at handover | Decided by the Owner, not by the PO who recorded it. Shortages found after handover stay with the placing PO. **(confirmed)** | H1 |
| Admin powers | An Admin can't change their own roles. Granting `owner` and every phone change need an Owner's approval; a new number works only after a code sent to it; the old number is warned by SMS. Granting `po` notifies Owners. **(confirmed)** | C3 |
| Spot checks | Apply `counted − system at check time` to current stock, never "set to counted". Checks expire after 24 hours **(confirmed)**. The checker can't be a Manager of that warehouse. | C4, M1 |
| Dev shortcuts | The app refuses to start outside development/test if `OTP_DEV_CODE` is set, SMS is `console`, Redis is missing or the origin isn't https. `flask seed` refuses outside development. | C5 |
| Admin PIN | Set only after the SMS code proves the phone. Locks per phone+IP, plus an account lock with an alert. | H2, M16 |
| Push | Endpoints must be https on a known push service; subscriptions are tied to the session and removed on logout. | H3 |
| Photos | `files` records which record a photo belongs to; one photo, one record; deny by default. Presigned POST with a size range; check the object on attach. | H4, M6 |
| Sessions | Session tokens stored as SHA-256 (searchable), not Argon2. Role and warehouse re-checked on every request. | H5, M8 |
| Stock code | `move_stock()` creates missing rows, locks in a fixed order, retries deadlocks. | H6 |
| Rate limits | Shared Redis storage, per-phone limits first, `TRUSTED_PROXIES` for the real client IP, OTP row locked on verify. | H7 |
| Idempotency | `client_ref` is unique per user and tied to a hash of the request. | H8 |
| Organisations | New top level: an `organisations` table with one row, Kadabu. Every top-level record (people, warehouses, products, expense types, drivers, customers, orders, sales, stock requests, spot checks, expense claims, audit log) carries `organisation_id`. Child rows belong through their parent. Numbers and names are unique per organisation. Future-proofing only: the app never creates a second organisation. | Faiz, 8 Dec |
| Smaller fixes | See the audit report for M2–M17 and L1–L13; each is reflected in the relevant section below. | M, L |


This guide is the full specification for building the server behind the Kadabu Central Log app. It is written so you can build it phase by phase with Claude in a claude.ai Project, using Python, Flask and PostgreSQL, and so a human developer can check the result.

## How to use this guide with Claude

Build the backend in eight phases, one claude.ai chat per phase inside a Claude Project. Claude writes complete files in the chat; you save them on your computer, run them, and paste back any errors. Don't start a phase until the previous one's tests pass. The app's screens already exist in the working prototype; the backend's job is to store data safely and enforce the business rules.

**Which Claude to use**

| Option | Included in your Pro plan? | How it works | Best for |
| --- | --- | --- | --- |
| claude.ai chat in a Project | Yes | You copy code from the chat into files and run it yourself. | Starting now with what you know. This guide is written for this. |
| Claude Code | Yes, Pro includes it (terminal, or the Claude desktop app) | Claude edits the files and runs the tests on your computer itself. | Saving the copy-paste work once the project grows. The same phase prompts work there. |
| Claude API | No, it is billed separately through the Claude Console | Pay-per-use access for software you build. | Not needed to build this backend. Only if the app itself should call Claude later. |

**Set up once**

1. On your computer install Python 3.12 or newer, PostgreSQL 16 (or create a free hosted Postgres database), Git, and a code editor such as VS Code.
2. Create a folder `kadabu-api` and run `git init` in it.
3. In claude.ai create a Project called "Kadabu backend".
4. Add to the Project's knowledge: this guide (export it as Markdown or PDF) and the prototype's HTML file. Claude can then read both in every chat.
5. Paste the Project instructions from the Build plan section into the Project's custom instructions.

**How each phase works**

1. Start a **new chat** in the Project and paste that phase's prompt. Ask Claude to list the files it will create before writing any.
2. Ask for **complete files**, each with its path on the first line (for example `# app/services/orders.py`), never fragments to merge by hand.
3. Save each file, then run the commands Claude gives (`pip install -r requirements.txt`, `flask db upgrade`, `pytest`).
4. If anything fails, paste the **full** error output back into the same chat.
5. When the phase's tests pass, commit: `git add . && git commit -m "phase 3 done"`.
6. Ask Claude for a short phase summary (files added, decisions made). Save it as `docs/PROGRESS.md` and replace the old copy in Project knowledge.
7. Also upload the files later phases build on (`app/models.py`, `app/rules/`, `app/services/stock.py`) to Project knowledge, replacing older versions, so the next chat works from the real code.

**Tips**

- Chats get slow and forgetful when very long. Start a fresh chat for each phase, or sooner if it drifts.
- Review anything touching stock, money or permissions before you accept it. Ask "Which rule in the guide does this enforce, and which test proves it?"
- When the guide and the prototype disagree, **the guide wins**. Note the difference in `docs/DECISIONS.md`.

**What done looks like**

- Every screen in the prototype works against the real API, with the demo data replaced by the database.
- Every rule in the Core rules section is enforced by the server and covered by a pytest test.
- The API runs in production with HTTPS, daily backups, error alerts and real SMS sign-in codes.

**Words used in this guide**

| Term | Meaning |
| --- | --- |
| PO | Procurement Officer |
| Manager | Warehouse Manager (one warehouse) |
| POS | POS Manager (sells at one warehouse) |
| Pack | The unit of stock. All quantities are whole packs. |
| Mismatch | A delivery where the count is lower than ordered or handed over. Status `review`. |
| Active role | The single role a user is working as right now. Permissions use this, not every role they hold. |
| Ledger | The append-only list of every stock movement. Stock levels are derived from it. |

## Stack and architecture

Use one Python Flask API in front of a PostgreSQL database. It is a single, well-tested service that is easy to build with Claude, and Postgres transactions keep stock and money correct.

| Part | Recommendation | Why |
| --- | --- | --- |
| Language | Python 3.12 or newer | Readable, and Claude writes it reliably. |
| Web framework | Flask 3 with the app-factory pattern and one blueprint per area | Small and clear; each area (orders, stock, sales) lives in its own folder. |
| Database | PostgreSQL 16 or newer, managed (e.g. Neon, Supabase Postgres, Render, Railway) | Transactions and row locks protect stock counts. |
| Database access | SQLAlchemy 2.0 with Flask-SQLAlchemy; migrations with Flask-Migrate (Alembic) | Typed models; every schema change is a migration in the repository. |
| Validation | Pydantic v2 models for every request body and query | One place that defines what each endpoint accepts; clean error messages. |
| Password and code hashing | argon2-cffi for PINs, sign-in codes and invite codes; SHA-256 for random session tokens | Short secrets need a slow salted hash; a 32-byte random token needs a fast hash that can be looked up by index. |
| Rate limiting | Flask-Limiter with Redis storage | Limits shared by every Gunicorn worker. |
| Photos | S3-compatible storage (Cloudflare R2 or AWS S3) through boto3, with pre-signed uploads | Phones upload straight to storage; the API only stores the file key. |
| Sign-in codes | An SMS provider that delivers reliably to Nigerian networks (for example Termii or Africa's Talking) | Compare price and delivery rates before choosing. |
| Push notifications | Web Push with VAPID keys (`pywebpush`) | Works for an installed PWA on Android; iOS needs the app added to the home screen. |
| Background jobs | RQ with a managed Redis | Sends SMS and push without slowing requests; retries on failure. |
| Web server | Gunicorn | Runs Flask in production. |
| Tests | pytest with a real test database | Rules are tested against real Postgres, not mocks. |
| Code quality | ruff (lint and format) | Consistent code. |
| Hosting | A managed host (Render, Railway or Fly.io) in a European region close to Nigeria | Little server maintenance. |

&#91;embedded content: system architecture · 1 API, 4 services\]

The phone never talks to the database, SMS or push services directly; only photo files skip the API, using short-lived upload links the API signs.

**Shape of the code**

```
kadabu-api/
  wsgi.py                 # app = create_app()
  requirements.txt
  app/
    __init__.py           # create_app(): config, extensions, blueprints, error handlers
    config.py             # settings from environment variables, checked at start-up
    extensions.py         # db, migrate, limiter
    errors.py             # ApiError and the JSON error format
    models/               # SQLAlchemy models (see Database schema)
    schemas/              # Pydantic request and response models
    auth/                 # OTP, PIN, sessions, role switching, @requires decorator
    rules/                # permissions table and who-may-decide functions
    services/
      users.py setup.py drivers.py
      orders.py           # state machine and its actions
      stock.py            # ledger: the only code that changes stock
      stock_requests.py spot_checks.py
      sales.py expenses.py notifications.py uploads.py
    blueprints/           # thin views: parse input, call a service, return JSON
      auth.py users.py setup.py orders.py stock.py sales.py expenses.py notifications.py
    jobs/                 # RQ tasks: SMS, push, nightly ledger check
    cli.py                # flask seed, flask opening-stock
  migrations/             # Alembic
  tests/
    conftest.py           # test app, test database, logged-in clients per role
```

Keep every business rule in a service function (for example `orders.accept_mismatch(actor, session, order_id)`), never in a view function. Views only validate input with Pydantic, call the service, and return the result. That way each rule has one home and one set of tests.

For anything that changes stock or money, do the work in one transaction and lock the rows first. The real code is `app/services/stock.py`; the shape is:

```python
def move_stock(movements):
    keys = sorted({(m.warehouse_id, m.product_id) for m in movements})   # fixed lock order: no deadlocks
    db.session.execute(insert(StockLevel)                               # first delivery: create the row
        .values([{"warehouse_id": w, "product_id": p, "packs": 0} for w, p in keys])
        .on_conflict_do_nothing())
    levels = {(l.warehouse_id, l.product_id): l for l in db.session.execute(
        select(StockLevel).where(tuple_(StockLevel.warehouse_id, StockLevel.product_id).in_(keys))
        .order_by(StockLevel.warehouse_id, StockLevel.product_id)
        .with_for_update()).scalars()}                                  # SELECT ... FOR UPDATE
    # check every result stays >= 0, else ApiError(409, "INSUFFICIENT_STOCK", ..., {"available": n})
    # update balances and insert one stock_movements row per movement; the caller commits

run_in_transaction(lambda: (create_sale_rows(), move_stock(moves)))     # commits; retries deadlocks/lock timeouts
```

Use one transaction per request: services don't open their own nested `db.session.begin()` (it fails in Flask-SQLAlchemy once a query has run). The app's database user has `statement_timeout = 15s` and `lock_timeout = 5s`, so a stuck lock can't hold a worker.

**Front end changes**

The prototype keeps everything in the browser's localStorage. Replace that with calls to this API: the shared `S` state becomes data fetched per screen, and each action (`A`) and form (`F`) handler calls the matching endpoint in the API reference.

## Roles, sign-in and sessions

There are five roles, and one person can hold several of them. Every request is checked against the **active role** in the session, and approval rules are also checked against the user's **full list of roles**, so switching screens can't get around them.

| Role | Code | Does | Never does |
| --- | --- | --- | --- |
| Admin | `admin` | Creates people, assigns roles, issues invite codes; manages warehouses, products, expense types. | Sees or decides orders, stock, sales or expenses. |
| Business Owner | `owner` | Sees everything; approves and pays Procurement Officers' expense claims. | Changes stock, decides mismatches. |
| Procurement Officer | `po` | Places orders, records drivers, runs each trip, decides mismatches on their own orders, approves stock requests, does spot checks, logs expense claims. | Decides a mismatch on someone else's order, approves their own stock request or claim. |
| Warehouse Manager | `manager` | Counts deliveries in, reports damage, loss and count differences for their warehouse. | Changes stock directly, logs expense claims. |
| POS Manager | `pos` | Sells to walk-in wholesalers at their warehouse, takes deposits and balances, issues receipts. | Changes stock except by selling. |

Drivers are **not** users. They are records (name, phone) that a PO attaches to orders.

### Creating accounts

1. Only an active Admin can create a user: name, phone, one or more roles, and a warehouse if any role is `manager` or `pos`. If `owner` is among the roles, the user is created without it and an Owner must approve the grant. Adding a `po` notifies all Owners.
2. The server normalises the phone to E.164 (`+2348030001002`) and rejects duplicates among non-removed users.
3. The server generates a 6-character invite code from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no 0/O or 1/I), stores only its hash, and returns the code once so the Admin can share it.
4. A new code can be issued at any time; it replaces the old one. Codes expire after 7 days (configurable).
5. The first successful sign-in with the code marks the user `joined_at`, clears the invite and notifies all Admins. Until then the person can't use normal sign-in. A wrong invite code gets the same response as a right one but no SMS.

### Normal sign-in (phone + SMS code)

1. `POST /auth/otp/send` with a phone. If the phone belongs to an active user who has joined (or to an approved phone change), the server sends a **6-digit** code by SMS. Respond the same way whether or not the phone exists, so nobody can probe for numbers; the per-phone send limit also applies to unknown phones.
2. Codes last 5 minutes and allow 5 wrong tries. Sending a new code cancels the old one. At most 3 sends per phone per 15 minutes and 20 per IP per hour. At most **10 wrong codes per phone per 24 hours** across all codes; then sign-in is locked for that phone and Admins get an alert. Verify locks the code row (`FOR UPDATE`) so parallel guesses can't share one attempt count.
3. `POST /auth/otp/verify` with phone + code. On success the server creates a session.
4. Choosing the active role:
   - User holds exactly one role other than `admin` → that role is active.
   - User holds several non-admin roles → the response lists them and the app asks "How are you working today?" (`POST /auth/role`).
   - User holds only `admin` → reply `ADMIN_SIGNIN_REQUIRED`; they must use Admin sign-in.

### Admin sign-in (PIN, then SMS code)

1. `POST /auth/admin/pin` with phone + PIN (4–6 digits). If the PIN is right, an SMS code follows; `POST /auth/otp/verify` then gives a session with active role `admin`, verified for 12 hours.
2. **First time (no PIN yet):** the same call sends an SMS code without asking for a PIN. Only after that code is verified may the user set a PIN with `POST /auth/admin/pin/set` `{pin, pinRepeat}`. Never let anyone set a PIN before the SMS step: whoever knows the phone could otherwise set it first.
3. PINs are stored as Argon2id hashes. Wrong PINs are limited to 5 per 15 minutes per phone **and IP**, so a stranger can't lock the real Admin out. 20 wrong PINs on one account lock PIN sign-in for an hour and alert the other Admins.

### Switching role

- `POST /auth/role` with the target role. It must be one the user holds.
- Switching to `admin` requires the PIN unless the session is already `admin_verified`.
- Every switch is written to the audit log.

### Sessions

- Use an opaque, random session token (32 bytes) sent as an HttpOnly, Secure, SameSite=Lax cookie. Store only its **SHA-256** hash in `sessions` (a salted Argon2 hash can't be looked up). Every sign-in issues a new token.
- Sessions last 30 days and slide forward on use. Admin verification lasts 12 hours, then the PIN is asked again.
- Removing a user, removing a role, changing a warehouse or applying a phone change ends all of that user's sessions. On every request the server re-reads the user's roles and warehouse; a session whose active role was removed must choose again.
- `last_seen_at` and the sliding expiry are written at most every 5 minutes, not on every 30-second poll.

### Editing people

- Only Admins edit people. An Admin **cannot change any of their own roles** or remove themselves.
- Granting `owner` creates a request an Owner must approve (`GET /user-changes`, `POST /user-changes/:id/decide`). Nobody approves a request they made.
- **Changing a phone** creates a request an Owner must approve. After approval, the new number works only when the person signs in with a code sent to it; then the phone is swapped and all sessions end. The old number gets an SMS warning when the change is asked for. Without this, an Admin could point the Owner's or a PO's account at their own phone.
- Any edit to an Owner's account notifies all Owners.
- There must always be at least one active `owner` and one active `admin`. Check this with the role rows locked, so two removals at once can't both pass.
- Removing the `admin` role clears the PIN.
- Removing a user sets `removed_at`; history keeps their name. Removed users cannot sign in.
- When roles are saved, return warnings (not errors) for risky combinations:
  - `po` + `manager`: "Their own stock requests go to another PO, they can't count orders they placed or recorded, they can't decide mismatches they counted, and they can't spot-check their own warehouse."
  - `manager` + `pos`: "The same person receives and sells stock. Spot checks matter more."

## Database schema

The schema below is the target. Money is stored as whole naira in `bigint`, quantities as whole packs in `integer`, and every time as `timestamptz` in UTC (shown to users in Africa/Lagos time). Records are never hard-deleted once anything refers to them; use `removed_at` or `archived_at` instead.

| Group | Tables |
| --- | --- |
| Organisation (top level) | `organisations` |
| People and access | `users`, `user_roles`, `sessions`, `otp_codes`, `audit_log` |
| Setup | `warehouses`, `products`, `expense_types`, `drivers` |
| Orders | `orders`, `order_items`, `order_events` |
| Stock | `stock_levels`, `stock_movements`, `stock_requests`, `stock_request_lines`, `spot_checks`, `spot_check_lines` |
| Sales | `customers`, `sales`, `sale_items`, `sale_payments` |
| Money out | `expense_claims` |
| Messages | `notifications`, `push_subscriptions` |
| Files | `files` |

```sql
-- ===== People and access =====
CREATE TYPE role_code AS ENUM ('admin','owner','po','manager','pos');

CREATE TABLE users (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name             text NOT NULL,
  phone            text NOT NULL,              -- E.164, e.g. +2348030001002
  warehouse_id     uuid REFERENCES warehouses(id), -- required if manager or pos
  pin_hash         text,                       -- admins only
  pin_failed       int  NOT NULL DEFAULT 0,
  pin_locked_until timestamptz,
  invite_code_hash text,
  invite_expires   timestamptz,
  joined_at        timestamptz,
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  removed_at       timestamptz
);
CREATE UNIQUE INDEX users_phone_active ON users(phone) WHERE removed_at IS NULL;

CREATE TABLE user_roles (
  user_id uuid REFERENCES users(id),
  role    role_code NOT NULL,
  PRIMARY KEY (user_id, role)
);

CREATE TABLE sessions (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        uuid NOT NULL REFERENCES users(id),
  token_hash     text NOT NULL UNIQUE,
  active_role    role_code,
  admin_verified_until timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at   timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz NOT NULL,
  revoked_at     timestamptz
);

CREATE TABLE otp_codes (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  phone      text NOT NULL,
  code_hash  text NOT NULL,
  attempts   int  NOT NULL DEFAULT 0,
  expires_at timestamptz NOT NULL,
  used_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (            -- append-only
  id         bigserial PRIMARY KEY,
  actor_id   uuid REFERENCES users(id),
  actor_role role_code,
  action     text NOT NULL,          -- e.g. 'order.mismatch.accept'
  entity     text NOT NULL,          -- e.g. 'order'
  entity_id  text NOT NULL,
  data       jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ===== Setup =====
CREATE TABLE warehouses (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL, state text NOT NULL, city text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), archived_at timestamptz
);

CREATE TABLE products (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,                 -- e.g. 'Malt drink 33cl · 24-pack'
  price_naira bigint NOT NULL CHECK (price_naira >= 0),  -- selling price per pack
  created_at timestamptz NOT NULL DEFAULT now(), archived_at timestamptz
);

CREATE TABLE expense_types (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL UNIQUE,          -- Fuel, Loading, Driver pay, Tolls, Offloading...
  archived_at timestamptz
);

CREATE TABLE drivers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  phone text NOT NULL,
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX drivers_phone ON drivers(phone);

-- ===== Orders =====
CREATE TYPE order_status AS ENUM
  ('assigned','invoiced','in_transit','delivered','review','received','cancelled');

CREATE TABLE orders (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  number        text NOT NULL UNIQUE,  -- KDB-0001, from a sequence
  warehouse_id  uuid NOT NULL REFERENCES warehouses(id),
  driver_id     uuid NOT NULL REFERENCES drivers(id),
  placed_by     uuid NOT NULL REFERENCES users(id),   -- the PO
  counter_id    uuid REFERENCES users(id),            -- manager chosen to count
  status        order_status NOT NULL DEFAULT 'assigned',
  note          text,
  eta           timestamptz,
  invoiced_at   timestamptz,
  departed_at   timestamptz,
  arrived_at    timestamptz,
  counted_at    timestamptz,
  received_at   timestamptz,
  -- mismatch report (status = review)
  review_reason text,
  review_note   text,
  review_by     uuid REFERENCES users(id),
  review_at     timestamptz,
  decided_by    uuid REFERENCES users(id),
  decided_at    timestamptz,
  decision      text CHECK (decision IN ('accepted','recount')),
  version       int NOT NULL DEFAULT 1,  -- optimistic locking
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE SEQUENCE order_number_seq;

CREATE TABLE order_items (
  order_id    uuid REFERENCES orders(id),
  product_id  uuid REFERENCES products(id),
  qty_ordered int NOT NULL CHECK (qty_ordered > 0),
  qty_handed  int CHECK (qty_handed >= 0),     -- what the driver handed over
  qty_counted int CHECK (qty_counted >= 0),    -- what the manager counted
  PRIMARY KEY (order_id, product_id)
);

CREATE TABLE order_events (           -- append-only timeline
  id         bigserial PRIMARY KEY,
  order_id   uuid NOT NULL REFERENCES orders(id),
  actor_id   uuid REFERENCES users(id), -- null = system
  type       text NOT NULL,            -- placed, invoice, departed, delay, arrived, counted, mismatch, accepted, recount, note, photo
  text       text NOT NULL,
  file_id    uuid REFERENCES files(id),
  data       jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ===== Stock =====
CREATE TABLE stock_levels (           -- cached balance, updated in the same transaction as each movement
  warehouse_id uuid REFERENCES warehouses(id),
  product_id   uuid REFERENCES products(id),
  packs        int NOT NULL DEFAULT 0 CHECK (packs >= 0),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (warehouse_id, product_id)
);

CREATE TYPE movement_kind AS ENUM
  ('delivery','sale','sale_void','loss','count_fix','spot_check','opening');

CREATE TABLE stock_movements (        -- append-only ledger
  id           bigserial PRIMARY KEY,
  warehouse_id uuid NOT NULL REFERENCES warehouses(id),
  product_id   uuid NOT NULL REFERENCES products(id),
  delta        int  NOT NULL CHECK (delta <> 0),  -- + in, - out
  kind         movement_kind NOT NULL,
  reason       text,
  order_id     uuid REFERENCES orders(id),
  sale_id      uuid REFERENCES sales(id),
  stock_request_id uuid REFERENCES stock_requests(id),
  spot_check_id    uuid REFERENCES spot_checks(id),
  requested_by uuid REFERENCES users(id),
  approved_by  uuid REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE stock_requests (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  number       text NOT NULL UNIQUE,   -- SR-0001
  warehouse_id uuid NOT NULL REFERENCES warehouses(id),
  kind         text NOT NULL CHECK (kind IN ('loss','count')),
  reason       text NOT NULL,
  note         text,
  file_id      uuid REFERENCES files(id),
  requested_by uuid NOT NULL REFERENCES users(id),
  status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
  decided_by   uuid REFERENCES users(id),
  decided_at   timestamptz,
  decision_note text,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE stock_request_lines (
  request_id   uuid REFERENCES stock_requests(id),
  product_id   uuid REFERENCES products(id),
  system_packs int NOT NULL,           -- stock when the request was made
  delta        int NOT NULL CHECK (delta <> 0),
  PRIMARY KEY (request_id, product_id)
);

CREATE TABLE spot_checks (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  warehouse_id uuid NOT NULL REFERENCES warehouses(id),
  done_by      uuid NOT NULL REFERENCES users(id),
  applied_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE spot_check_lines (
  spot_check_id uuid REFERENCES spot_checks(id),
  product_id    uuid REFERENCES products(id),
  system_packs  int NOT NULL,
  counted_packs int NOT NULL CHECK (counted_packs >= 0),
  PRIMARY KEY (spot_check_id, product_id)
);

-- ===== Sales =====
CREATE TABLE customers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL, phone text,
  warehouse_id uuid NOT NULL REFERENCES warehouses(id),
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sales (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  number       text NOT NULL UNIQUE,   -- S-1001
  warehouse_id uuid NOT NULL REFERENCES warehouses(id),
  sold_by      uuid NOT NULL REFERENCES users(id),
  customer_id  uuid REFERENCES customers(id), -- null = walk-in, full payment only
  total_naira  bigint NOT NULL CHECK (total_naira > 0),
  paid_naira   bigint NOT NULL DEFAULT 0,   -- cached sum of payments
  pay_mode     text NOT NULL CHECK (pay_mode IN ('full','deposit','later')),
  voided_at    timestamptz, voided_by uuid REFERENCES users(id), void_reason text,
  client_ref   text UNIQUE,             -- idempotency key from the phone
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (paid_naira >= 0 AND paid_naira <= total_naira)
);
CREATE TABLE sale_items (
  sale_id    uuid REFERENCES sales(id),
  product_id uuid REFERENCES products(id),
  qty        int NOT NULL CHECK (qty > 0),
  price_naira bigint NOT NULL,          -- price at the time of sale
  PRIMARY KEY (sale_id, product_id)
);
CREATE TABLE sale_payments (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  sale_id     uuid NOT NULL REFERENCES sales(id),
  amount_naira bigint NOT NULL CHECK (amount_naira > 0),
  method      text NOT NULL CHECK (method IN ('cash','transfer','card')),
  taken_by    uuid NOT NULL REFERENCES users(id),
  client_ref  text UNIQUE,
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- ===== Money out =====
CREATE TABLE expense_claims (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  type_id      uuid NOT NULL REFERENCES expense_types(id),
  amount_naira bigint NOT NULL CHECK (amount_naira > 0),
  claimed_by   uuid NOT NULL REFERENCES users(id),
  order_id     uuid REFERENCES orders(id),
  note         text,
  file_id      uuid REFERENCES files(id),   -- receipt photo
  status       text NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending','approved','rejected','reimbursed')),
  decided_by   uuid REFERENCES users(id), decided_at timestamptz, decision_note text,
  paid_by      uuid REFERENCES users(id), paid_at timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);

-- ===== Messages and files =====
CREATE TABLE notifications (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     uuid NOT NULL REFERENCES users(id),
  actor_id    uuid REFERENCES users(id),
  kind        text NOT NULL,   -- order, road, delay, delivered, alert, received, info, stock, expense, sold, joined
  text        text NOT NULL,
  order_id    uuid REFERENCES orders(id),
  expense_id  uuid REFERENCES expense_claims(id),
  stock_request_id uuid REFERENCES stock_requests(id),
  sale_id     uuid REFERENCES sales(id),
  read_at     timestamptz,
  done_label  text,            -- e.g. 'Approved', set when the task is finished anywhere
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX notifications_user ON notifications(user_id, created_at DESC);

CREATE TABLE push_subscriptions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id),
  endpoint text NOT NULL UNIQUE, p256dh text NOT NULL, auth text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE files (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  storage_key text NOT NULL UNIQUE,
  kind        text NOT NULL CHECK (kind IN ('invoice','damage','receipt','stock')),
  mime        text NOT NULL, bytes int NOT NULL,
  uploaded_by uuid NOT NULL REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now()
);
```

Create tables in dependency order in the real migration (for example `files` and `warehouses` before `users` and `orders`); the listing above is grouped for reading.

**Organisations.** Above everything sits `organisations (id, name, slug, created_at, archived_at)`, holding one row: Kadabu (`slug = 'kadabu'`). These tables carry `organisation_id uuid NOT NULL REFERENCES organisations(id)`: `users`, `audit_log`, `warehouses`, `products`, `expense_types`, `drivers`, `orders`, `stock_requests`, `spot_checks`, `customers`, `sales`, `expense_claims`. Every other table belongs to an organisation through its parent (an order item through its order, a ledger row through its warehouse, a session through its user). `orders.number`, `sales.number`, `stock_requests.number`, `expense_types.name` and `drivers.phone` are unique per organisation. A person's phone stays unique across the whole database, so sign-in by phone needs no organisation picker; revisit this if one person ever works for two organisations. Migration `0002_organisations.py` added this without removing anything and put all existing rows under Kadabu.

**Changes to the schema in v2.** The migration `migrations/versions/0001_initial_schema.py` in the repository is the source of truth; it differs from the listing above as follows.

| Table | Change | Why |
| --- | --- | --- |
| all `bigserial` ids | Kept as `bigint` identity columns | Listing above |
| `otp_codes` | `purpose` (`signin`, `admin`, `admin_setup`, `invite`, `phone_change`); index on `(phone, created_at)` | One code table for every flow; fast lookups |
| `sessions` | `pin_setup_until`; index on `user_id`; `token_hash` is SHA-256 | PIN set only after SMS; revoking all sessions |
| `user_change_requests` (new) | `kind` (`phone`, `grant_owner`), `new_phone`, `status`, `requested_by`, `decided_by`, `applied_at` | Owner approval of risky Admin changes |
| `orders` | `handover_by`, `cancelled_at`, `cancel_reason`; CHECK counter ≠ placer and ≠ handover recorder | Separation of duties |
| `order_items` | CHECK `qty_handed ≤ qty_ordered`, `qty_counted ≤ qty_handed` | Integrity in the database, not just code |
| `stock_movements` | CHECK each `kind` carries its link and sign; unique `(order_id, product_id)` for deliveries, `(sale_id, product_id, kind)` for sales, `(warehouse_id, product_id)` for opening | Nothing received or loaded twice |
| `stock_requests` | status `cancelled`; CHECK decider ≠ requester | Superseded requests; no self-approval |
| `files` | `entity`, `entity_id`, `attached_at`; allowed MIME types and max 8 MB as CHECKs | Photo access by linked record |
| `sales`, `sale_payments` | `client_ref` unique per user (`sold_by` / `taken_by`), plus `request_hash`; walk-in only with `full` as a CHECK | Repeats can't return someone else's sale |
| `customers` | unique `(warehouse_id, phone)` where phone is set | No duplicate debtors |
| `expense_claims` | CHECK decider and payer ≠ claimant | No self-approval |
| `notifications` | `user_change_id`, `subject_user_id`; CHECK recipient ≠ actor | Never notify the actor |
| `push_subscriptions` | `session_id`; https endpoints only | Removed on logout |
| sequences | `order_number_seq`, `stock_request_number_seq`, `sale_number_seq` (from 1001) | Human numbers |
| append-only tables | Trigger refuses `UPDATE`, `DELETE`, `TRUNCATE` for every user, as well as the grants in `scripts/db_roles.sql` | Ledger can't be rewritten |


**Indexes to add:** `orders(warehouse_id, status)`, `orders(placed_by, status)`, `orders(counter_id, status)`, `stock_movements(warehouse_id, product_id, created_at)`, `stock_requests(status)`, `sales(warehouse_id, created_at)`, `expense_claims(status)`, `expense_claims(claimed_by, created_at)`, `order_events(order_id, created_at)`, `sale_payments(sale_id)`, `sessions(user_id)`, `otp_codes(phone, created_at)`, `notifications` on each linked record id, and a partial index on `sales` where `paid_naira < total_naira AND voided_at IS NULL` for the Owed list.

## Core rules the server must enforce

The whole app exists to stop stock and money going missing, so these rules live on the server and each one needs at least one test. Put the "who may decide" checks in `app/rules/` as plain functions that both routes and tests use.

### Stock

1. **Nobody types a stock number.** Stock changes only through four paths: a received order, a sale (or its void), an approved stock request, or an applied spot check.
2. **Every change is a ledger row.** Each path inserts into `stock_movements` and updates `stock_levels` in the **same database transaction**. If either fails, both roll back.
3. **Lock before you change.** Read `stock_levels` with `SELECT … FOR UPDATE` for the affected rows, so two sales at once can't both take the last packs.
4. **Stock can't go below zero.** The `CHECK (packs >= 0)` constraint is the last line of defence; return `INSUFFICIENT_STOCK` with the available amount before it fires.
5. **A mismatch holds stock.** While an order is `review`, none of its packs are added.
6. **Ledger and balance must agree.** A nightly job compares `SUM(delta)` per warehouse and product with `stock_levels`, in one `REPEATABLE READ` snapshot, and alerts Owners and Admins on any difference (`flask ledger-check`).

### Who decides what

| Decision | Who may decide | Never |
| --- | --- | --- |
| Order mismatch, short **after** handover (counted < handed) | The PO who placed the order. If that PO is removed, any other active PO. | The counter, Owner, Admin, anyone else. |
| Order mismatch, short **at** handover (handed < ordered) **(confirmed)** | An active Owner. | The PO who recorded the handover, the counter, Admin. |
| Counting a delivery | The Manager chosen at arrival: active, same warehouse. | The PO who placed the order or recorded the handover, even if they also hold `manager`. |
| Stock request (loss or count) | Any active PO other than the requester. | The requester, even if they also hold `po`. |
| Spot check (do and apply) | Any active PO who is not a Manager of that warehouse. | Owner, Admin, Manager, POS; a PO who manages that warehouse. |
| Expense claim (approve, reject, mark paid) | The Owner. | The claimant. |

Write these as functions such as:

```python
# app/rules/deciders.py  (real code in the repository; the important parts)

def can_be_counter(order, candidate):
    return (candidate.is_active and candidate.has_role("manager")
            and candidate.warehouse_id == order.warehouse_id
            and candidate.id not in (order.placed_by, order.handover_by))

def mismatch_deciders(order, items, users):
    if any(i.qty_handed < i.qty_ordered for i in items):          # short at handover -> Owners
        return [u.id for u in users if u.is_active and u.has_role("owner")
                and u.id not in (order.counter_id, order.handover_by)]
    placer = next((u for u in users if u.id == order.placed_by), None)
    if placer and placer.is_active and placer.has_role("po") and placer.id != order.counter_id:
        return [placer.id]
    return [u.id for u in users if u.is_active and u.has_role("po") and u.id != order.counter_id]

def can_spot_check(actor, session, warehouse_id):
    return session.active_role == "po" and not (actor.has_role("manager") and actor.warehouse_id == warehouse_id)
```

### Money

1. Amounts are whole naira (`bigint`). Reject decimals and negatives.
2. A sale's total is calculated on the server from current product prices. Never trust a total sent by the phone.
3. Full payment: paid = total. Deposit: 0 < paid < total. Pay later: paid = 0 and a named customer is required.
4. A balance payment can't exceed what is still owed.
5. Payments are never edited or deleted. A mistake is fixed by voiding the sale (see Point of sale).

### Records and history

1. `order_events`, `stock_movements`, `sale_payments` and `audit_log` are append-only. The database user the API runs as should have no `UPDATE` or `DELETE` rights on them.
2. Every decision stores who made it and when (`decided_by`, `decided_at`).
3. Every state-changing request writes one `audit_log` row with the actor, their active role, the action and the key data.
4. Removing people, warehouses or products never removes history.

### Concurrency and repeats

1. State changes check the current status inside the transaction (`UPDATE orders SET … WHERE id = $1 AND status = 'review'`). If no row changes, return `STALE_STATE` so the app can refresh.
2. Sales and payments accept a `client_ref` from the phone. A repeat by **the same user with the same body** returns the original result instead of creating a duplicate, which matters on weak mobile networks. The same key with a different body, or from another user, gets `409 IDEMPOTENCY_CONFLICT`. Two repeats at once: catch the unique-key error and return the stored result.
3. Map database constraint errors to `409`, never `500`, and never show SQL to the user.

## Orders

An order is a truckload bought in Lagos for one warehouse. It moves through six statuses, and stock is added only when it reaches `received`. The PO runs every step up to arrival on the driver's behalf, because drivers don't use the app.

&#91;embedded content: order statuses · 6 states, 1 loop\]

At `review`, the placing PO decides shortages found after handover; an Owner decides shortages recorded at handover. `cancelled` (before departure) is left off the picture.

| Action | Endpoint | From → to | Who | Checks | Side effects |
| --- | --- | --- | --- | --- | --- |
| Place order | `POST /orders` | new → `assigned` | PO | Warehouse active; driver exists or new driver name + phone given; at least one product with qty > 0; products active. | Number `KDB-` + next sequence, padded to 4. Event `placed`. Notify the warehouse's Managers and the Owner. |
| Upload invoice | `POST /orders/:id/invoice` | `assigned` → `invoiced` | PO who placed it | Photo file of kind `invoice` uploaded by this user. | Set `invoiced_at`. Event `invoice` with the file. |
| Driver left Lagos | `POST /orders/:id/depart` | `invoiced` → `in_transit` | PO who placed it | — | Set `departed_at`; `eta` = now + 2 days (or value sent). Event `departed`. Notify the warehouse's Managers with the driver's name and phone. |
| Report delay | `POST /orders/:id/delay` | stays `in_transit` | PO who placed it | Reason one of: Heavy traffic, Truck breakdown, Checkpoint or police stop, Bad road or weather, Other. Optional new ETA. | Event `delay`. Notify the warehouse's Managers and the Owner. |
| Truck arrived | `POST /orders/:id/arrive` | `in_transit` → `delivered` | PO who placed it | `handed` qty per product (0 ≤ handed ≤ ordered); `counter_id` passes `can_be_counter` (active Manager of that warehouse, not the placer, not the person recording the handover). Store `handover_by`. | Set `arrived_at`, `qty_handed`. Event `arrived`. Notify the counter (task: Count now) and the Owner. If any handed < ordered, also send an alert to the Owner. |
| Count, all match | `POST /orders/:id/count` | `delivered` → `received` | The chosen counter (active role `manager`, same warehouse) | `counted` qty per product, 0 ≤ counted ≤ handed. | Set `qty_counted`, `counted_at`, `received_at`. Add a `delivery` movement per product. Event `counted`. Notify the PO and Owner. |
| Count, short | `POST /orders/:id/count` | `delivered` → `review` | Same | Any counted < ordered → reason required (Damaged in transit, Short-shipped by supplier, Missing on arrival, Other) and a photo of kind `damage` not used on any other record. | Set review fields. **No stock added.** Event `mismatch` with the photo. Notify the deciders from `mismatch_deciders` (placing PO, or Owners for a handover shortage) with a task; the Owner always gets at least info. |
| Accept mismatch | `POST /orders/:id/review` `{decision:"accept"}` | `review` → `received` | `canDecideMismatch` | Optional note. | Add a `delivery` movement for the **counted** packs per product. Set `decided_*`, `received_at`. Event `accepted`. Notify counter, Owner. |
| Ask for recount | `POST /orders/:id/review` `{decision:"recount"}` | `review` → `delivered` | `canDecideMismatch` | Optional note. | Clear `qty_counted` and review fields (they stay in the event log). Event `recount`. Notify the counter (task: Count again). |
| Cancel | `POST /orders/:id/cancel` | `assigned` or `invoiced` → `cancelled` | PO who placed it | Reason required. | Set `cancelled_at`, `cancel_reason`. Event `cancelled`. Notify Managers and Owner. **(confirmed)** |
| Change counter | `POST /orders/:id/counter` | stays `delivered` or `review` | PO who placed it (any PO if removed) | New counter passes `can_be_counter`. | Event `note`. Notify old and new counter. Needed when the chosen counter leaves or moves warehouse, or the order is stuck. |

**Rules for every order action**

- Check the status inside the update (`WHERE status = $expected`). If it has moved on, return `STALE_STATE`.
- If the placing PO is removed, any other active PO may run the trip steps for that order.
- Every action adds an `order_events` row so the order's Activity log shows who did what and when.
- Increase `version` on every change.

**What the order screen needs** (`GET /orders/:id`)

The prototype's order screen shows: order number, status, Lagos → warehouse, placed date and person, packs ordered, expected/arrived/received date, driver name and phone, an items table (ordered, handed over, counted), progress with a time and person for each milestone, documents and photos, the mismatch report when status is `review`, and the activity log. Return all of this in one response, plus `can` flags so the app knows which buttons to show, for example:

```json
{
  "id": "…", "number": "KDB-0137", "status": "review",
  "warehouse": {"id": "…", "name": "Kaduna Warehouse", "city": "Kaduna"},
  "driver": {"name": "Yusuf Bello", "phone": "+2348030001005"},
  "placedBy": {"id": "…", "name": "Abdullahi Garba"},
  "counter": {"id": "…", "name": "Sani Danjuma"},
  "milestones": {"placedAt": "…", "invoicedAt": "…", "departedAt": "…", "arrivedAt": "…", "receivedAt": null, "eta": "…"},
  "items": [{"productId": "…", "name": "Malt drink 33cl", "ordered": 400, "handed": 400, "counted": 388}],
  "totals": {"ordered": 700, "handed": 700, "counted": 688},
  "review": {"by": {"name": "Sani Danjuma"}, "at": "…", "reason": "Damaged in transit", "photoUrl": "…",
             "shortAtHandover": 0, "shortAfterHandover": 12, "deciders": ["Abdullahi Garba"]},
  "files": [{"kind": "invoice", "url": "…", "at": "…"}],
  "events": [{"at": "…", "actor": "Sani", "type": "mismatch", "text": "…"}],
  "can": {"uploadInvoice": false, "depart": false, "arrive": false, "count": false, "decideMismatch": true}
}
```

**Order list** (`GET /orders`): filter by `status`, `warehouse_id`, `placed_by`, and `needs_me=true` (mismatches the caller can decide). Managers and POS only ever get their own warehouse. Admin gets `403`.

## Stock requests, spot checks and the ledger

Warehouse Managers can't change stock; they ask, and a Procurement Officer decides. Every change that is approved becomes a ledger row with who asked and who approved.

### Stock levels

- `GET /stock?warehouse_id=` returns packs per product with each product's price. Managers and POS see only their warehouse; PO and Owner see all; Admin gets `403`.
- `GET /stock/movements?warehouse_id=&product_id=&from=&to=` returns the ledger, newest first, with the person who asked and approved. Visible to PO and Owner.

### Report damage or loss (`kind = loss`)

1. Manager sends `POST /stock-requests` with `kind:"loss"`, one product, packs (1 ≤ packs ≤ current stock), reason (Damaged in store, Expired, Missing), note, and a **required** photo.
2. The server saves `system_packs` (stock at that moment) and `delta = -packs`, status `pending`. Stock does not change.
3. All active POs except the requester are notified with Approve and Reject tasks.

### Report a count difference (`kind = count`)

1. Manager sends `POST /stock-requests` with `kind:"count"` and the real count for each product they recounted. The server keeps only lines where counted ≠ system and stores `delta = counted - system`.
2. Reason (Miscount at last delivery, Found extra stock, Stock missing) and a **required** note; photo optional.
3. At least one line must differ, or reply `NOTHING_CHANGED`.
4. Same notifications as above.

### Deciding a request

`POST /stock-requests/:id/decide` with `{approve: true|false, note?}`, allowed only when `canDecideStockRequest` is true.

- **Approve**: in one transaction, lock the stock rows, check the result stays ≥ 0 (stock may have moved since the request; if it would go negative return `INSUFFICIENT_STOCK`), insert a movement per line (`kind` = `loss` or `count_fix`, `requested_by`, `approved_by`), update `stock_levels`, set the request `approved`.
- **Reject**: set `rejected`. Nothing else changes.
- A pending `count` request for a product is set `cancelled` when a spot check or another count fix for that warehouse and product is applied, and any pending request expires (`cancelled`) after 7 days, so an old correction can't be applied twice.
- Guard every decision with `WHERE status = 'pending'`.
- Notify the requester. Mark the other POs' notifications for that request as done with the outcome.

### Spot checks

1. A PO who is not a Manager of that warehouse starts `POST /spot-checks` with a counted figure for **every** active product **and every archived product that still has stock**. The server stores `system_packs` per line.
2. The response shows the differences. Nothing changes yet.
3. `POST /spot-checks/:id/apply` applies the **difference found at check time**: for each line where `counted ≠ system_packs`, insert a `spot_check` movement of `counted − system_packs` against the current stock. Never set stock to the counted figure: sales made after the count would be erased and the packs would reappear. Refuse a check older than 24 hours **(confirmed)**, and guard with `WHERE applied_at IS NULL` so it applies once.
4. Notify the warehouse's Managers that stock was corrected, with the differences.

### Owner's stock differences view

`GET /reports/stock-differences?days=30` (days counted in Africa/Lagos time) returns, per warehouse and per person who asked: packs written off (`loss`), net count fixes (`count_fix` + `spot_check`). **Delivery shortages are not included**; they belong to their orders and appear in the orders reports.

### Opening stock

When the system goes live, stock is loaded once with `kind = opening` movements through `flask opening-stock --warehouse <id> --file opening.csv` (not an endpoint), recorded in the audit log. It refuses to run twice for the same warehouse.

## Point of sale

The POS Manager sells to wholesalers who walk in; there are no online orders. Stock leaves the moment a sale is saved, whatever was paid.

### Making a sale

`POST /sales` (active role `pos`, warehouse = the user's warehouse):

```json
{
  "clientRef": "pos-u9-1733650000-7",
  "customerId": "…",                // or "newCustomer": {"name": "Bala Stores", "phone": "0803…"}, or null for walk-in
  "items": [{"productId": "…", "qty": 20}],
  "payMode": "deposit",              // full | deposit | later
  "payment": {"amount": 100000, "method": "transfer"}  // omitted for later
}
```

In one transaction the server:

1. Returns the earlier result if this user already used `clientRef` with the same body; `409 IDEMPOTENCY_CONFLICT` if the body differs.
2. Locks `stock_levels` for the products and checks each qty ≤ stock; otherwise `INSUFFICIENT_STOCK` with what is available.
3. Computes `total` from current product prices and stores each line's price.
4. Validates payment: `full` → amount = total; `deposit` → 0 < amount < total; `later` → no payment and a customer is required. Walk-in (no customer) only with `full`.
5. Creates the customer if new (name required, phone optional, normalised; an existing customer with that phone at this warehouse is reused). An existing `customerId` must belong to the sale's warehouse.
6. Inserts the sale, items, the payment (if any), and a `sale` movement (negative) per product; updates stock.
7. Numbers the sale `S-` + next sequence (from 1001).
8. Notifies the Owner ("\[POS Manager\] sold 20 packs to Bala Stores for ₦250,000, ₦100,000 paid").

The response includes the receipt data (see below).

### Taking a balance payment

`POST /sales/:id/payments` with `{clientRef, amount, method}`. Allowed for `pos` at the sale's warehouse, not on a voided sale. Lock the sale row (`FOR UPDATE`), then check amount > 0 and ≤ balance, so two payments at once can't overpay. Updates `paid_naira`. Notifies the Owner.

### Lists

- `GET /sales?warehouse_id=&from=&to=` — POS sees their warehouse; Owner sees all.
- `GET /sales/owed` — sales with a balance, oldest first, with customer name and phone.
- `GET /customers?warehouse_id=&q=` — search by name or phone for the checkout picker.
- `GET /reports/sales-today` — total sold, total collected and total owed, per warehouse, for the Owner's overview. "Today" is the Africa/Lagos day, not UTC.

### Receipts

`GET /sales/:id/receipt` returns everything the 80 mm receipt prints: business name, warehouse, sale number, date and time, served by, customer, lines (product, qty, price, line total), total, each payment (amount, method, date), amount paid, balance. The phone renders and prints it, sends it on WhatsApp with a `wa.me` link to the customer's number, or uses the phone's share sheet. The server does not send WhatsApp messages.

### Voiding a sale (new, not in the prototype)

Mistakes happen at the till, and the money rules say voiding is the only fix, so build this **before go-live** **(confirmed)**. Rule: the POS Manager asks to void with a reason (`POST /sales/:id/void-request`), a PO approves, and approval adds `sale_void` movements to put the stock back and marks the sale voided. Money already taken must be refunded in person and is recorded as a note. Build it in phase 6 with the rest of the point of sale.

## Expense claims

Only Procurement Officers claim money back (fuel, loading, tolls, driver pay and similar), and only the Business Owner approves and pays it.

| Step | Endpoint | Who | Rule | Notify |
| --- | --- | --- | --- | --- |
| Log a claim | `POST /expenses` | Active role `po` | Type (active expense type), amount > 0, optional order (must exist), note, receipt photo (kind `receipt`, recommended). Status `pending`. | All active Owners (tasks: Approve, Reject). |
| Approve | `POST /expenses/:id/approve` | Active role `owner`, not the claimant | Status must be `pending`. Optional note. | Claimant. |
| Reject | `POST /expenses/:id/reject` | Same | Status `pending`. Reason recommended. | Claimant. |
| Mark as paid | `POST /expenses/:id/pay` | Same | Status `approved`. | Claimant. |

- `GET /expenses?status=&claimed_by=&from=&to=` — a PO sees their own claims; the Owner sees all.
- `GET /reports/expenses?from=&to=` — totals by type and by order, for the Owner.
- A claim linked to an order shows on that order's Documents and Activity log.
- Admin and Manager and POS get `403` on every expense endpoint.
- Expense types are managed by Admin (`/expense-types`): add, rename, archive. A used type can be archived but not deleted.

## Notifications and push

Notifications are built so someone who reads little can finish the task from the notification itself. Each one stores who caused it, its kind, and a link to the order, stock request, claim or sale, so the app can show a one-tap task button.

| Event | Kind | Recipients | Task button in the app |
| --- | --- | --- | --- |
| Order placed | `order` | The warehouse's Managers, Owner | Open order |
| Driver left Lagos | `road` | The warehouse's Managers | Open order |
| Delay reported | `delay` | The warehouse's Managers, Owner | Open order |
| Truck arrived | `delivered` | The chosen counter, Owner | Count what arrived |
| Driver handed over fewer than ordered | `alert` | Owner | Open order |
| Count matched, stock added | `received` | Placing PO, Owner | Open order |
| Mismatch raised | `alert` | The mismatch deciders (placing PO), Owner (info) | Review mismatch / View mismatch |
| Mismatch accepted | `received` | Counter, Owner | Open order |
| Recount asked | `delivered` | Counter | Count again |
| Stock request sent | `stock` | Active POs except the requester | Approve / Reject |
| Stock request decided | `stock` | Requester | Open |
| Spot check applied | `stock` | The warehouse's Managers | Open |
| Expense claimed | `expense` | Owners | Approve / Reject |
| Claim approved, rejected or paid | `expense` | Claimant | Open claim |
| Sale made | `sold` | Owner | Open sale |
| Balance paid | `sold` | Owner | Open sale |
| Someone joined with an invite code | `joined` | Admins | Open person |
| Void asked for | `void` | Active POs except the requester | Approve / Reject |
| Void approved or rejected | `void` | Owner and requester (approved), requester (rejected) | Open sale |

Never notify the person who caused the event.

### Endpoints

- `GET /notifications?cursor=` — newest first, 30 per page, with `unreadCount`. Each item includes the linked record's current state and the task buttons the caller may use now (computed by the same rule functions), so a task already done elsewhere shows its outcome instead.
- `POST /notifications/:id/read`, `POST /notifications/read-all`.
- When a task is completed anywhere (for example the order screen), set `done_label` ("Approved", "Counted", "Paid") and `read_at` on every notification linked to that record for that user.
- Tab badges: `GET /me/badges` returns counts per tab (for example mismatches the PO can decide plus unread order notifications).

### Push

- `POST /push/subscribe` stores the browser's Web Push subscription; `DELETE /push/subscribe` removes it. Accept only `https` endpoints on known push services (`fcm.googleapis.com`, `updates.push.services.mozilla.com`, `*.push.apple.com`, `*.notify.windows.com`), or the server can be made to call internal addresses. An endpoint already stored is moved to the new user and session; logout deletes the session's subscriptions, so a shared phone stops getting the previous user's alerts.
- After the transaction that created a notification row commits, a background job sends a push: title from the kind (for example "Mismatch"), body = the text, and a URL to open (for example `/orders/KDB-0137`). Remove subscriptions that return 404 or 410.
- Push is a nudge only. The notification list is the source of truth, so nothing is lost if a push fails.
- The app shows new notifications as a pop-up at the top of the screen that then goes into the bell. Poll `GET /me/badges` every 30 seconds while the app is open, or use Server-Sent Events later.

### SMS

SMS is used for sign-in codes and account-security warnings (a phone change was asked for). Send through the job queue with a short retry window (a code is useless after 5 minutes); if Redis is down, send directly so sign-in still works. Log the provider's delivery status. Keep SMS text short and plain: "Your Kadabu code is 482193. It expires in 5 minutes. Never share it."

## API reference

All endpoints are JSON over HTTPS under `/api/v1`, authenticated by the session cookie except the sign-in endpoints. "Role" means the session's active role. Generate an OpenAPI file from the Pydantic models (spectree or flask-openapi3 can do this) so the front end and tests share one contract.

### Conventions

- IDs are UUIDs; human numbers (`KDB-0137`, `S-1001`, `SR-0004`) are also accepted where noted with `:ref`.
- Phones are accepted in local (`0803 000 1002`) or E.164 form and always returned as E.164.
- Lists use cursor paging: `?cursor=&limit=` (default 30, max 100) and return `{items, nextCursor}`.
- Times are ISO 8601 in UTC.
- Every response that shows a record includes `can` flags for the actions the caller may take.

### Errors

Errors return `{ "error": { "code": "INSUFFICIENT_STOCK", "message": "Only 12 packs of Malt drink 33cl left.", "details": {…} } }`. Messages are written for the person using the app.

| HTTP | Code | When |
| --- | --- | --- |
| 400 | `VALIDATION` | Body or query fails the schema. `details` lists the fields. |
| 401 | `NOT_SIGNED_IN` | No or expired session. |
| 401 | `CODE_WRONG`, `CODE_EXPIRED`, `PIN_WRONG` | Sign-in failures. |
| 403 | `FORBIDDEN` | Active role may not do this. |
| 403 | `NOT_YOUR_DECISION` | Rule check failed, e.g. deciding someone else's mismatch or your own request. |
| 403 | `ADMIN_SIGNIN_REQUIRED`, `PIN_REQUIRED` | Admin-only flows. |
| 404 | `NOT_FOUND` | Record missing or outside the caller's warehouse. |
| 409 | `STALE_STATE` | Record changed since the app loaded it. |
| 409 | `INSUFFICIENT_STOCK` | Not enough packs. `details.available`. |
| 409 | `IN_USE` | Delete blocked (warehouse with stock or moving orders, product in stock, etc.). |
| 409 | `NOTHING_CHANGED` | Count request with no differences. |
| 409 | `IDEMPOTENCY_CONFLICT` | `clientRef` reused with a different body. |
| 409 | `LAST_OF_ROLE` | Removing the last active Owner or Admin. |
| 409 | `PHONE_TAKEN` | Phone already used by an active person. |
| 409 | `BUSY` | Lock wait or deadlock after retries; try again. |
| 403 | `ROLE_REQUIRED` | Signed in but no active role chosen yet. |
| 429 | `TOO_MANY_TRIES` | Rate limit on codes, PINs or requests. |

### Endpoints

| Area | Method and path | Role | Purpose |
| --- | --- | --- | --- |
| Auth | `POST /auth/otp/send` | public | Send a sign-in code. |
| Auth | `POST /auth/otp/verify` | public | Verify code; start session; return user, roles, active role or role choice. |
| Auth | `POST /auth/invite` | public | Phone + invite code → sends SMS code for first sign-in. |
| Auth | `POST /auth/admin/pin` | public | Phone + PIN → then OTP. With no PIN yet: sends an OTP for PIN setup. |
| Auth | `POST /auth/admin/pin/set` | signed in after setup OTP | Set the first PIN. |
| Auth | `POST /auth/owner/pin` | owner, signed in less than 15 minutes ago | Set the Owner PIN used to approve and pay claims (once). |
| Auth | `POST /auth/role` | signed in | Switch active role (PIN for admin). |
| Auth | `POST /auth/logout` | signed in | End session. |
| Me | `GET /me` | signed in | User, roles, active role, warehouse. |
| Me | `GET /me/badges` | signed in | Counts per tab. |
| People | `GET /users` | admin | List people with roles and joined state. |
| People | `POST /users` | admin | Create; returns invite code once and any role warnings. |
| People | `PATCH /users/:id` | admin | Edit name, phone, roles, warehouse. |
| People | `DELETE /users/:id` | admin | Remove (soft). |
| People | `POST /users/:id/invite-code` | admin | New invite code (only before they join). |
| People | `GET /user-changes`, `POST /user-changes/:id/decide` | owner | Approve or reject owner grants and phone changes. |
| Setup | `GET/POST /warehouses`, `PATCH/DELETE /warehouses/:id` | admin (read: all signed in) | Manage warehouses. |
| Setup | `GET/POST /products`, `PATCH/DELETE /products/:id` | admin (read: all signed in) | Manage products and prices. |
| Setup | `GET/POST /expense-types`, `PATCH/DELETE /expense-types/:id` | admin (read: po, owner) | Manage expense types. |
| Setup | `GET /drivers`, `POST /drivers` | po | Pick or add drivers. |
| Orders | `GET /orders` | po, owner, manager (own WH) | List with filters. |
| Orders | `POST /orders` | po | Place an order. |
| Orders | `GET /orders/:ref` | po, owner, manager (own WH) | Full order record. |
| Orders | `POST /orders/:ref/invoice` | po | Upload invoice. |
| Orders | `POST /orders/:ref/depart` | po | Driver left Lagos. |
| Orders | `POST /orders/:ref/delay` | po | Report a delay. |
| Orders | `POST /orders/:ref/arrive` | po | Truck arrived; handed-over counts; choose counter. |
| Orders | `POST /orders/:ref/count` | manager | Count in; may raise a mismatch. |
| Orders | `POST /orders/:ref/review` | po or owner (decider) | Accept or ask for recount. |
| Orders | `POST /orders/:ref/cancel` | po | Cancel before departure. |
| Orders | `POST /orders/:ref/counter` | po | Choose a new counter. |
| Stock | `GET /stock` | po, owner, manager, pos | Levels. |
| Stock | `GET /stock/movements` | po, owner | Ledger. |
| Stock | `POST /stock-requests`, `GET /stock-requests` | manager (create); po, owner, manager (read) | Ask for a stock change. |
| Stock | `POST /stock-requests/:id/decide` | po (not requester) | Approve or reject. |
| Stock | `POST /spot-checks`, `POST /spot-checks/:id/apply`, `GET /spot-checks` | po not managing that warehouse (owner may read) | Spot checks. |
| Sales | `POST /sales`, `GET /sales`, `GET /sales/:ref` | pos (create); pos, owner (read) | Sales. |
| Sales | `POST /sales/:ref/payments` | pos | Balance payment. |
| Sales | `POST /sales/:ref/void-request`, `POST /sales/:ref/void` (`{approve, note}`), `GET /sales/void-requests` | pos (ask); po (decide, list) | Void a wrong sale. |
| Sales | `GET /sales/owed` | pos, owner | Money still owed. |
| Sales | `GET /sales/:ref/receipt` | pos, owner | Receipt data. |
| Sales | `GET/POST /customers` | pos | Find or add a wholesaler. |
| Expenses | `POST /expenses`, `GET /expenses` | po (own); owner (all) | Claims. |
| Expenses | `POST /expenses/:id/approve`, `/reject`, `/pay` | owner | Decide and pay (approve and pay need `pin`). |
| Reports | `GET /reports/overview` | owner | Packs received this week, stock per warehouse, sales today, orders moving, claims waiting. |
| Reports | `GET /reports/stock-differences` | owner, po | Losses and count fixes. |
| Reports | `GET /reports/expenses`, `GET /reports/sales-today`, `GET /reports/sales` | owner | Totals. |
| Notifications | `GET /notifications`, `POST /notifications/:id/read`, `POST /notifications/read-all` | signed in | Bell. |
| Push | `GET /push/key`, `POST /push/subscribe`, `DELETE /push/subscribe` | signed in | Web Push (public VAPID key, subscribe, unsubscribe). |
| Files | `POST /uploads` | signed in (by role per kind) | Get a pre-signed upload URL; returns `fileId`. |
| Files | `GET /files/:id` | anyone allowed to see the linked record | Short-lived signed download URL. |

### Uploads

1. The app calls `POST /uploads` with `{kind, mime, bytes}`. Allowed: `image/jpeg`, `image/png`, `image/webp`, up to 8 MB. The phone shrinks photos to about 1600 px **and strips location data** before upload.
2. The server returns `{fileId, uploadUrl, fields}`: a **presigned POST** (valid 10 minutes) with a fixed `Content-Type` and a `content-length-range` condition, so storage itself refuses other types and sizes. The app uploads straight to storage.
3. The app sends `fileId` with the action (invoice, count, stock request, claim). The server checks the file row belongs to the caller, matches the kind, **has never been attached**, and that the object exists with the right type and size (`HEAD`). It then sets `entity`, `entity_id` and `attached_at`.
4. `GET /files/:id` loads the linked record and applies that record's read rule; unattached files are visible only to the uploader. Deny by default.
5. Download links are signed, expire after 10 minutes and are served with `Content-Disposition: attachment`. Storage buckets are private. A nightly job deletes unattached files older than a day.

## Permissions matrix

Read it as "can the active role do this?" Own WH = only the user's warehouse. Rule = also subject to the who-decides function in Core rules.

| Action | Admin | Owner | PO | Manager | POS |
| --- | --- | --- | --- | --- | --- |
| Create, edit, remove people; invite codes | Yes (not their own roles) | — | — | — | — |
| Approve owner grants and phone changes | — | Rule (not the requester) | — | — | — |
| Manage warehouses, products, expense types | Yes | — | — | — | — |
| See orders | — | All | All | Own WH | — |
| Place orders, add drivers | — | — | Yes | — | — |
| Invoice, depart, delay, arrive | — | — | Rule (placing PO) | — | — |
| Count a delivery | — | — | — | Rule (chosen counter, own WH) | — |
| Read a mismatch report | — | Yes | Yes | Own WH | — |
| Decide a mismatch | — | Rule (handover shortage) | Rule (placing PO, after-handover shortage) | — | — |
| See stock levels | — | All | All | Own WH | Own WH |
| See the stock ledger | — | Yes | Yes | — | — |
| Ask for a stock change | — | — | — | Own WH | — |
| Approve or reject a stock change | — | — | Rule (not requester) | — | — |
| Spot check and apply | — | — | Rule (not a Manager of that warehouse) | — | — |
| Make sales, take payments, add customers, receipts | — | — | — | — | Own WH |
| See sales and money owed | — | All | — | — | Own WH |
| Log an expense claim | — | — | Yes | — | — |
| Approve, reject, pay claims | — | Rule (not claimant) | — | — | — |
| Owner reports | — | Yes | Stock differences only | — | — |

Implement this as one table in code (`app/rules/permissions.py`) mapping each action to allowed roles, and check it with a decorator on every view, for example `@requires("po")` or `@requires("manager", own_warehouse=True)`. Then apply the who-decides functions inside the service for the "Rule" cells. Write one pytest test per cell that says "—" to prove it returns `403`.

## Testing

Every rule gets a test against a real Postgres test database, reset before each test file. These scenarios are the acceptance tests: a phase is done when its scenarios pass.

### Seed data (`flask seed`)

Matches the prototype so screens can be compared side by side. In development and test the code in `OTP_DEV_CODE` (6 digits, e.g. `123456`) also works, and the SMS is printed to the console; the Admin PIN is `1234`. `flask seed` only runs in development or test, on an empty database.

| Person | Phone | Roles | Warehouse |
| --- | --- | --- | --- |
| Alhaji Umar Bello | 0803 000 1002 | owner | — |
| Musa Abdullahi | 0803 000 1003 | admin, po | — |
| Abdullahi Garba | 0803 000 1012 | po | — |
| Hauwa Bukar | 0803 000 1006 | manager | Maiduguri |
| Babagana Modu | 0803 000 1008 | manager | Maiduguri |
| Sani Danjuma | 0803 000 1007 | manager | Kaduna |
| Fatima Garba | 0803 000 1009 | manager (not yet joined, invite KD7Q2M) | Kaduna |
| Aisha Lawan | 0803 000 1010 | pos | Maiduguri |
| Grace Audu | 0803 000 1011 | pos | Kaduna |

| Product | Price per pack |
| --- | --- |
| Malt drink 33cl · 24-pack | ₦12,500 |
| Soft drink 35cl · 12-pack | ₦6,800 |
| Energy drink 50cl · 24-pack | ₦14,000 |
| Bottled water 75cl · 12-pack | ₦3,200 |

Also seed: Maiduguri Warehouse (Baga Road, Borno) and Kaduna Warehouse (Kachia Road, Kaduna South), a few drivers, expense types, one order in each status including **KDB-0137 in `review`** (placed by Abdullahi, counted by Sani, 12 packs short, "Damaged in transit"), one pending stock request, one pending PO expense claim, and sales with a deposit balance. Take exact names, phones and quantities from `docs/prototype.html` (the `seed()` function).

### Acceptance scenarios

**Sign-in and roles**

- [ ] Unknown phone gets the same response as a known one, and no SMS is sent.
- [ ] Codes are 6 digits; only the newest works.
- [ ] Wrong code 5 times locks the code; a 6th correct code fails.
- [ ] 10 wrong codes in a day across several codes lock the phone; Admins are alerted.
- [ ] A first PIN can't be set without first verifying an SMS code.
- [ ] An Admin can't change their own roles; granting `owner` and changing a phone wait for an Owner's approval; the new number works only after its own code.
- [ ] The app refuses to start in production with `OTP_DEV_CODE` set.
- [ ] Invite code works once, sets `joined_at`, notifies Admins.
- [ ] Admin-only user is refused normal sign-in with `ADMIN_SIGNIN_REQUIRED`.
- [ ] Musa (admin + po) signs in normally as po; switching to admin asks for the PIN.
- [ ] Admin cannot remove their own admin role; last owner and last admin cannot be removed.
- [ ] Removing a user ends their sessions.

**Orders**

- [ ] PO places an order → `KDB-` number, status `assigned`, Managers and Owner notified.
- [ ] Invoice without a photo is refused; with photo → `invoiced`.
- [ ] A different PO cannot depart or arrive someone else's order while the placer is active.
- [ ] Arrive with handed < ordered → Owner gets an alert.
- [ ] Count all match → `received`, stock up by counted packs, ledger rows with `kind = delivery`.
- [ ] Count short without photo or reason → `VALIDATION`.
- [ ] Count short → `review`, **stock unchanged**, placing PO notified with a task, Owner informed.
- [ ] Owner, Admin, Manager and another PO all get `NOT_YOUR_DECISION` / `FORBIDDEN` on `/review`.
- [ ] Placing PO accepts → `received`, stock up by counted packs only.
- [ ] Placing PO asks for recount → `delivered`, counts cleared, counter notified.
- [ ] Placing PO removed → another PO (not the counter) can decide.
- [ ] Arrive with handed < ordered, then count → `review` decided by the Owner; the placing PO gets `NOT_YOUR_DECISION`.
- [ ] A user with `po` + `manager` cannot be chosen as counter for an order they placed or recorded.
- [ ] Counter removed while `delivered` → placing PO can choose a new counter.
- [ ] Two accepts at once → one succeeds, the other gets `STALE_STATE`; stock added once.
- [ ] Admin gets `403` on every order endpoint.

**Stock**

- [ ] Manager loss request without photo → refused; with photo → pending, stock unchanged.
- [ ] Loss of more packs than in stock → refused.
- [ ] Requester who is also a PO cannot approve their own request.
- [ ] Another PO approves → stock down, ledger row with `requested_by` and `approved_by`.
- [ ] Approval that would take stock below zero (stock sold meanwhile) → `INSUFFICIENT_STOCK`.
- [ ] Owner cannot approve requests or run spot checks.
- [ ] Spot check apply adds `counted − system at check time`; a sale made between the check and applying stays counted. Applying twice is refused; a check older than 24 hours is refused.
- [ ] A PO who is also a Manager can't spot-check their own warehouse.
- [ ] Notifies Managers.
- [ ] Nightly check: `SUM(delta)` equals `stock_levels` for every row.

**Sales**

- [ ] Sale over stock → `INSUFFICIENT_STOCK`; no partial changes.
- [ ] Total is computed by the server even if the phone sends a different one.
- [ ] Deposit equal to total → refused; deposit 0 → refused.
- [ ] Pay later without a customer → refused.
- [ ] Same `clientRef` twice → one sale, same response. Same `clientRef` from another user or with a different body → `409`, no data from the first sale.
- [ ] Two balance payments at once for the full balance → one succeeds.
- [ ] A customer from another warehouse can't be used.
- [ ] Balance payment larger than owed → refused; exact balance → balance 0.
- [ ] Two POS sales for the last packs at once → one succeeds.
- [ ] POS at Kaduna cannot sell from or see Maiduguri.

**Expenses**

- [ ] Manager and POS get `403` on `POST /expenses`.
- [ ] PO claim → Owners notified with tasks.
- [ ] A user holding both owner and po cannot approve their own claim.
- [ ] Pay before approve → refused.

**Notifications**

- [ ] The person who caused an event is never notified about it.
- [ ] Accepting a mismatch from the order screen marks the linked notification done with "Accepted".

Also run the load check: 20 POS sales per second for one minute with correct final stock (`scripts/load_stock.py`; first result on 8 Dec 2026: 1,200 of 1,200 sales, final stock and ledger correct, p50 11 ms, p95 14 ms on a local Postgres 16).

## Security, deployment and monitoring

The app handles stock worth millions of naira, so treat it like a money system: least access, full audit trail, tested backups.

### Security checklist

- [ ] HTTPS only, with HSTS. Session cookie: HttpOnly, Secure, SameSite=Lax.
- [ ] CSRF protection on state-changing requests: SameSite cookie, **plus** refuse any request whose `Origin` isn't `APP_ORIGIN`, plus JSON-only bodies.
- [ ] CORS limited to the app's own domain.
- [ ] Rate limits in Redis (shared by all workers): OTP send per phone and IP, OTP verify per IP plus the per-phone daily cap in the database, PIN per phone+IP, and a general per-user limit (120 a minute). Set `TRUSTED_PROXIES` to the exact number of proxies so the client IP can't be spoofed with `X-Forwarded-For`.
- [ ] PINs, codes and invite codes stored only as Argon2id hashes; session tokens only as SHA-256.
- [ ] The app refuses to start outside development/test with `OTP_DEV_CODE`, console SMS, no Redis, a short `SECRET_KEY` or a non-https origin.
- [ ] Request schemas are strict: no type coercion, unknown fields refused, upper bounds on quantities, amounts and list sizes.
- [ ] Push endpoints limited to known push services.
- [ ] Every query scoped by the caller's organisation, role and warehouse in the service layer; a Manager asking for another warehouse's order gets `404`, and a record from another organisation is always `404`.
- [ ] Secrets only in environment variables; `.env` never committed. Validate config at start-up.
- [ ] Database user for the API cannot `UPDATE`/`DELETE` append-only tables or run DDL. Migrations run as a separate user.
- [ ] Private storage bucket; signed URLs only; strip photo location data on upload where possible.
- [ ] Dependency audit in CI (`pip-audit`), and updates monthly.
- [ ] No personal data in logs beyond user IDs; mask phone numbers.

### Environments

| Environment | Purpose | Data |
| --- | --- | --- |
| Local | Building with Claude, on your computer | Seed data, the `OTP_DEV_CODE` (e.g. `123456`) works, SMS printed to the console |
| Staging | Testing on real phones before release | Test data (not `flask seed`), real SMS to team numbers only, no dev code |
| Production | The business | Real data, real SMS |

### Environment variables

```
FLASK_APP=wsgi.py
APP_ENV=development        # development | test | staging | production
SECRET_KEY=                # 32+ random characters
TRUSTED_PROXIES=1          # exact number of proxies in front of the app
DATABASE_URL=              # app user, e.g. postgresql+psycopg://...
DATABASE_MIGRATE_URL=      # migration user
REDIS_URL=                 # for RQ jobs
APP_ORIGIN=https://app.example.com
STORAGE_ENDPOINT= STORAGE_BUCKET= STORAGE_KEY= STORAGE_SECRET=
SMS_PROVIDER= SMS_API_KEY= SMS_SENDER_ID=
VAPID_PUBLIC_KEY= VAPID_PRIVATE_KEY= VAPID_SUBJECT=mailto:ops@example.com
DISPLAY_TZ=Africa/Lagos
OTP_DEV_CODE=123456        # development and test only; the app refuses to start elsewhere if set
```

Keep these in a `.env` file locally (loaded with python-dotenv) and in the host's settings in production. Add `.env` to `.gitignore`.

### Deployment

1. GitHub Actions: on every push run `ruff check`, then `pytest` against a Postgres service container.
2. On merge to `main`: deploy to staging, run `flask db upgrade`, then start Gunicorn (`gunicorn -w 3 wsgi:app`) and an RQ worker (`rq worker`).
3. Release to production by tagging a version; migrations run before the new version starts. Migrations must be backward-compatible for one release (add columns first, remove later).
4. A `GET /health` endpoint checks the database and Redis and returns the version.

### Backups

- Managed Postgres with daily backups and point-in-time recovery for at least 7 days.
- A weekly logical dump (`pg_dump`) copied to separate storage, kept 90 days.
- Restore a backup into staging once a month and run the ledger check on it. A backup that has never been restored is not a backup.
- Storage bucket versioning on, so deleted or replaced photos can be recovered.

### Monitoring

- Error tracking (for example Sentry) on the API and the PWA.
- Uptime check on `/health` every minute, alerting by SMS or email.
- Alerts for: ledger mismatch from the nightly job, SMS delivery failure rate above 10%, job queue backlog, 5xx rate above 1%.
- Structured JSON logs with a request ID on every line.

## Build plan for Claude

Eight phases, each in its own new chat inside the "Kadabu backend" Project. Paste the prompt, read Claude's plan, then ask it to write the files. Don't move on until the phase's acceptance tests pass on your computer.

### Project instructions (paste into the Project's custom instructions)

```markdown
You are helping build the backend for Kadabu Central Log, a PWA that tracks drink
packs bought in Lagos, trucked to warehouses (Maiduguri, Kaduna, later Kano) and
sold to walk-in wholesalers.

Source of truth
- "Kadabu Central Log - Backend Build Guide" in Project knowledge is the
  specification. Follow it exactly.
- The prototype HTML in Project knowledge shows every screen and the data it needs.
- If they disagree, the guide wins. Tell me so I can note it in docs/DECISIONS.md.
- docs/PROGRESS.md and any code files in Project knowledge show what is already built.

Stack
Python 3.12, Flask 3 (app factory + blueprints), PostgreSQL, SQLAlchemy 2.0 +
Flask-SQLAlchemy, Flask-Migrate (Alembic), Pydantic v2, argon2-cffi, Flask-Limiter,
boto3 (S3/R2), pywebpush, RQ + Redis, Gunicorn, pytest with a real test database, ruff.

Non-negotiable rules
- Stock changes only via: received order, sale/void, approved stock request,
  applied spot check. Every change = stock_movements row + stock_levels update in
  ONE transaction with SELECT ... FOR UPDATE.
- Nobody approves their own work. Use the functions in app/rules/.
- Mismatches: shortages after handover are decided by the placing PO; shortages at handover by an Owner. The counter is never the placer or the handover recorder and never decides.
- Owner never changes stock. Admin never touches orders, stock, sales or money.
- Money is whole naira (BIGINT). The server computes totals.
- Append-only tables are never updated or deleted.
- An Admin never changes their own roles; owner grants and phone changes need an Owner's approval.
- Spot checks apply the difference found at check time, never "set stock to counted".
- Business rules live in app/services/, not in view functions.
- Every top-level record has organisation_id; every query filters by the signed-in user's organisation. Kadabu is the only organisation; never create another.

How to answer me
- I copy your code into files myself, so always give COMPLETE files, each starting
  with a comment line holding its path, e.g. # app/services/orders.py
- Before writing code, list the files you will create or change and wait for my OK.
- Write pytest tests with every feature.
- End every answer with the exact commands to run and what I should see.
- When I paste an error, explain the cause in one line, then give the fixed file(s).
- Ask before adding a library or changing the schema beyond the guide.
- I am not a full-time developer: keep explanations short and plain.
```

### Phase prompts

Phases 1–3 are already built in the repository following this v2 guide (107 tests). Start new chats at phase 4, uploading `app/models/`, `app/rules/`, `app/services/stock.py` and `app/auth/` to Project knowledge.

**Phase 1 — Foundation (done)**

> This is phase 1. Read the Backend Build Guide. Set up the project skeleton: requirements.txt, wsgi.py, create\_app with config from environment variables, extensions, the JSON error format from "API reference", SQLAlchemy models for the full schema in "Database schema" and the first Alembic migration, request IDs and JSON logging, GET /health, pytest fixtures with a test database that resets per test, a `flask seed` command with the seed data from "Testing" (exact names and phones from the prototype), a GitHub Actions workflow, and a README explaining how I run it locally on Windows or Mac. List the files first.

**Phase 2 — Sign-in, sessions, people and setup (done)**

> This is phase 2. Build everything in "Roles, sign-in and sessions": OTP send/verify (in development, print the SMS to the console and accept OTP\_DEV\_CODE), invite codes, Admin PIN sign-in, server-side sessions in a cookie, role switching, the @requires decorator with the table from "Permissions matrix", and the Admin endpoints for people, warehouses, products and expense types. Make every "Sign-in and roles" acceptance test pass. List the files first.

**Phase 3 — Stock ledger (done)**

> This is phase 3. Build the stock core in app/services/stock.py: a move\_stock() function that takes a list of movements, locks stock\_levels rows with FOR UPDATE, refuses negatives, inserts ledger rows and updates balances in one transaction. Then GET /stock, GET /stock/movements, a `flask opening-stock` command, and the nightly ledger check as an RQ job. Include a test that runs two sales for the last packs at the same time and proves only one succeeds.

**Phase 4 — Orders and mismatches**

> This is phase 4. Build "Orders": the state machine, every action endpoint, drivers, pre-signed photo uploads, order events, GET /orders/\<ref> in the JSON shape shown, and the can flags. Use move\_stock() for received orders and the functions in app/rules/ for who may decide. Make every "Orders" acceptance test pass, including the two-accepts-at-once test. List the files first.

**Phase 5 — Stock requests and spot checks**

> This is phase 5. Build "Stock requests, spot checks and the ledger", including the Owner's stock differences report. Make every "Stock" acceptance test pass.

**Phase 6 — Point of sale and expenses**

> This is phase 6. Build "Point of sale" (sales, payments, customers, owed list, receipt data, client\_ref so repeats don't duplicate) and "Expense claims". Build sale voiding too (POS asks, a PO approves, stock goes back). Make the "Sales" and "Expenses" acceptance tests pass, and give me a small script for the load check.

**Phase 7 — Notifications, push and reports**

> This is phase 7. Build "Notifications and push": create notifications inside each service using the recipients table, never notify the actor, compute task buttons with the rule functions, done labels, GET /me/badges, Web Push sent from an RQ job, and the Owner overview and reports. Make the "Notifications" tests pass.

**Phase 8 — Connect the app and go live**

> This is phase 8. Connect the prototype to the API. First write an api.js file (fetch wrapper, error handling, cookie session). Then, one screen at a time starting with sign-in, show me exactly which functions in the prototype to replace and give the new versions, keeping the same design. Add a service worker for the PWA and push. Then walk me through "Security, deployment and monitoring": deploying to the host, setting environment variables, backups and alerts.

### After each phase

- Run the app and click through the matching prototype screens.
- Ask Claude: "List every rule from the guide this phase touches and the test that proves each one." Anything without a test isn't done.
- Ask for the phase summary, update `docs/PROGRESS.md` and the key code files in Project knowledge.
- Commit and tag (for example `git tag phase-4-done`).

If the copy-paste work becomes tiring, the same Project instructions and phase prompts work in Claude Code, which your Pro plan includes: it reads and edits the files and runs the tests itself. Save the instructions as `CLAUDE.md` at the project root.

## Open questions

These are not settled in the prototype. Phases 1–5 can start without them; settle each before the phase that needs it.

| Question | Needed by | Suggested default |
| --- | --- | --- |
| Which SMS provider, and who pays for the sender ID registration? | Phase 2 (staging) | Compare Termii and Africa's Talking on price and delivery to MTN, Airtel, Glo, 9mobile. |
| A PO decides mismatches on their own orders, and also records how many packs the driver handed over. Is the Owner's information-only notification enough of a check? | Phase 4 | **Changed in v2 (confirmed):** no. Handover shortages go to the Owner; review mismatch totals per PO monthly too. |
| Can a PO cancel an order before the truck leaves? | Phase 4 | Yes, with a reason, while `assigned` or `invoiced`. **(confirmed)** |
| How should a wrong sale be fixed? | Phase 6 | POS asks to void with a reason, a PO approves, stock goes back. **(confirmed; needed before go-live)** |
| Should goods on a deposit sale stay at the warehouse until fully paid? | Phase 6 | No; stock leaves at once, as today. |
| Is there a credit limit per wholesaler for Pay later? | Phase 6 | No limit at first; show each customer's total owed at checkout. |
| Does the warehouse need to work offline and sync later? | Phase 8 | Not at launch. `clientRef` already makes retries safe. |
| What does Kano need beyond a new warehouse? | Before Kano opens | Nothing; add the warehouse and its staff. |
| How long are photos and records kept, and who can export reports? | Phase 8 | Keep records for 7 years and photos for 2; Owner can export CSV. |
| Do drivers get paid through an expense type or a separate record? | Phase 6 | Expense type "Driver pay" linked to the order. |
| Should Owners also use a PIN? (audit M9) | Phase 6 | Yes, before approving or paying a claim, because SIM swap fraud is common. **(confirmed)** |
| What if the only Owner loses their phone? | Before go-live | Recovery is a database-level step by the developer with a written record; consider a second Owner. |
