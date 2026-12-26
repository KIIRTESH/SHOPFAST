# PostgreSQL & Migration Audit (Stages 1–10)

> **Live PostgreSQL Execution Status:** **`NOT TESTED`** (Neither `psql`, `pg_dump`, `pg_restore`, `postgres`, nor `docker` is installed in this sandbox.)  
> All findings below combine **code inspection** (tagged `Code-Verified`) and **SQLite verification** — SQLite passes are **never** substituted as PostgreSQL proof.

---

## 1. Compatibility & Schema Inspection Matrix

| Audit Area | Verified Code Mechanism | Potential PostgreSQL Failure Modes / Gaps Found | Status |
|---|---|---|---|
| **`asyncpg` URL & TLS Normalization** | `normalize_async_database_url()` ([config.py:10–39](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py#L10-L39)) converts `postgres://` / `postgresql://` -> `postgresql+asyncpg://`, strips `channel_binding` & `sslmode`, and builds TLS `ssl.create_default_context()` in [session.py:16](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/session.py#L16). | Rejects unrequested plaintext if `sslmode=require`; tested against URL parser & unit suite. Live Neon/PG handshake untested locally. | **Code-Verified / PG `NOT TESTED`** |
| **Datetime Timezone Handling** | Auth, session, orchestration, payment, inventory, and expiry code write `utc_now_naive()` / `session_expires_at()` (tz-naive UTC) matching `DateTime` columns (`UserSession`, `ShoppingSession`, `Order.*_at`, `StaffAuditLog`, `InventoryAuditLog`, `ProductPriceHistory`). | **`BUG-IND-011` (P2):** `TimestampMixin` (`Order.created_at`, `Payment.created_at`, `Cart.updated_at`, `User.created_at`) still defines `DateTime(timezone=True)` (`TIMESTAMPTZ` on PG), while `admin_service.py:854,946,951` compares `Order.created_at >= datetime.combine(date.today(), ...)` (naive local server date!). Must verify exact `TIMESTAMPTZ` query casting and UTC day boundaries on live PG. | **Mixed (`BUG-IND-011`) / PG `NOT TESTED`** |
| **Unique & Partial Indexes** | `uq_payments_order_simulated_success` uses SQLAlchemy `sqlite_where`/`postgresql_where` cleanly ([payment.py:25](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/payment.py#L25)); `init_db.py:216` branches PG `is_active = TRUE AND is_guest = FALSE` vs SQLite `1`/`0` for `uq_users_active_registered_email_lower`; `uq_inventory_audit_idempotency_key` checks `WHERE idempotency_key IS NOT NULL`. | Verify `init_db()` on empty + existing PG DBs actually builds all 3 partial indexes cleanly (`\di+ uq_*`). Note: adding `User.email` unique registration requires deduplicating legacy duplicate emails first (gracefully warns & skips index if pre-existing dups exist). | **Code-Verified / PG `NOT TESTED`** |
| **Foreign Keys & Delete Integrity** | Most FKs specify `ON DELETE CASCADE` (`order_items`, `payments`, `user_sessions`, `assignment_logs`, `cart_items.cart_id`) or `ON DELETE SET NULL` (`orders.user_id`, `carts.user_id`, `inventory_audit_logs`, `shopping_sessions`). | `CartItem.product_id -> products.id` and `Order.counter_id -> counters.id` have no `ON DELETE` clause (intended because products/counters are soft-deactivated via `is_active=False`, never hard-deleted). | **Code-Verified / PG `NOT TESTED`** |
| **Transactions, Locking & Deadlocks** | Multi-SKU `create_order` & `import_products_csv` sort barcodes lexicographically (`sorted(...)`) before row locks (`with_for_update()` on PG); atomic SQL `UPDATE ... WHERE stock_qty >= qty RETURNING` in `orders.py`; conditional `UPDATE ... RETURNING` single-winner transitions on `payments.py` `/pay`, `orchestration_service.py` `expire_stale_reservations`, and `admin.py` `/refund`; PG transaction advisory lock `pg_advisory_xact_lock(73019421)` serializes counter selection. | Deadlock risk is minimized via canonical barcode lock ordering, **but only real PostgreSQL concurrent stress testing proves lock waits & isolation levels (`READ COMMITTED`) hold under contention**. | **Code-Verified / PG `NOT TESTED`** |
| **Startup Migrations & Concurrency** | `_pg_startup_lock()` in [init_db.py:86–106](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py#L86-L106) acquires `pg_advisory_lock(73019499)`; `inspect(sync_conn)` checks existing columns before `ALTER TABLE` inside `conn.begin_nested()` savepoints; seed logic preserves edited product prices, names, and `is_active` flags on restart. | **`WEB_CONCURRENCY > 1` is now rejected** at startup (`_ensure_single_worker`), removing multi-worker contention in production. Notice SQLite `PRAGMA` statements are gated cleanly behind `is_sqlite`. | **Code-Verified / PG `NOT TESTED`** |

---

## 2. Mandatory PostgreSQL Verification Protocol (Before Production Switch)

Run against a **disposable staging PostgreSQL database** (never touch production):

```bash
export DATABASE_URL="postgresql+asyncpg://<USER>:<PASS>@<HOST>:5432/<STAGING_DB>?sslmode=require"
export ENVIRONMENT="production"
export ALLOW_DEFAULT_CREDENTIALS="false"
export REQUIRE_EXPLICIT_STAFF_HEARTBEAT="true"
export INITIAL_ADMIN_USERNAME="pilotadmin"
export INITIAL_ADMIN_PIN="<STRONG_PIN>"

cd /home/kiirtesh/SHOPFAST/shopfast/backend
# Run twice to confirm clean create + idempotent second startup
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"

# Inspect schema, FKs, and partial unique indexes
psql "$DATABASE_URL" -c "\dt" -c "\d orders" -c "\di+ uq_*"

# Execute entire test suite on disposable PG DB
ENVIRONMENT=development ../.venv/bin/python -m pytest -q
```
