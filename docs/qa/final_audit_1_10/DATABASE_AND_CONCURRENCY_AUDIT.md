# Database & Concurrency Audit (Stages 1–10)

> **Important Honesty Notice:** Local container tests ran exclusively against **SQLite (`sqlite+aiosqlite`)**. Neither `psql`, `pg_dump`, `pg_restore`, `postgres`, `sqlite3` CLI, nor `docker` is installed here. **Live PostgreSQL behavior and backup/restore are `NOT TESTED`.**

---

## 1. Concurrency & Transaction Integrity Audit

| Critical Path | Locking & Atomicity Mechanism | Fixed Stabilization Issues & Verified Evidence | Status |
|---|---|---|---|
| **Cart Item Mutations (`POST`/`PATCH`/`DELETE`)** | `_cart_lock(db)` (`_cart_locks` asyncio lock on SQLite; `.with_for_update()` on PG) inside `_ensure_cart_for_mutation()`, plus unique `(cart_id, product_barcode)` constraint recovery (`IntegrityError`). | **`BUG-STAB-001` Fixed:** `_load_cart_items_read` refreshes live `Product` price/name and sets `stock_qty = 0` on inactive/missing SKUs (never fake `99`); `PATCH` blocks `qty > 0` on inactive items (`400`). Concurrent 10-add cart test passes (`test_priority_fixes.py`). | **`PASS` (SQLite)** |
| **Order Creation & Stock Deduction** | `get_counter_lock(db)` (SQLite asyncio lock; `pg_advisory_xact_lock` on PG), coalesced sorted barcodes before conditional `UPDATE products SET stock_qty = stock_qty - qty WHERE stock_qty >= qty RETURNING`. | **`BUG-IND-005` Fixed:** Duplicate barcodes in `OrderCreate.items` merge before stock update and row insert so verification counts match accurately. | **`PASS` (SQLite)** |
| **Payment vs Expiry Race** | Single-winner conditional `UPDATE orders ... WHERE payment_status='PENDING' AND verification_status!='CANCELLED' RETURNING` on `/pay`, contrasted with `WHERE stock_released_at IS NULL` in `expire_stale_reservations()`. | Verified in `test_stage7_reliability_and_races.py`: concurrent `/pay` vs reservation expiry never double-releases stock or marks expired orders paid; `uq_payments_order_simulated_success` blocks duplicate settled payments. | **`PASS` (SQLite)** |
| **Admin Refund vs Adjust-Stock Race** | Conditional claim `UPDATE orders WHERE id = :id AND stock_released_at IS NULL RETURNING`. | **`BUG-STAB-002` Fixed:** Wrapped `refund_transaction` in `get_counter_lock(db)` + ordered `sorted(order.items, key=lambda i: i.product_barcode)` + PG `.with_for_update()` on `Order` and `Product`. Verified with `asyncio.gather(/refund, /adjust-stock)` in `test_stabilization_audit.py`. | **`PASS` (SQLite)** |
| **Read-Only `GET` Endpoints** | Removed mutating writes from Admin & Staff read endpoints. | **`BUG-STAB-003` Fixed:** Removed `expire_stale_sessions(db)` + `await db.commit()` from `GET /admin/customers`, `GET /admin/sessions`, and `GET /admin/carts` (`test_stabilization_audit.py`). | **`PASS`** |
| **CSV Import & Reconciliation** | CSV import sorts barcodes before locking; `POST /admin/products/{bc}/reconcile` rejects `409` while unpaid reservations hold units (`needs_reconciliation`) and enforces `expected_current_stock`. | Verified atomicity, negative/NaN rejection, and optimistic conflict (`test_stage6_inventory_reliability.py`, `test_stage7_reliability_and_races.py`). | **`PASS` (SQLite)** |

---

## 2. Schema, Migration & PostgreSQL Static Compatibility Review

- **URL & TLS Normalization ([config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py), [session.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/session.py)):** Converts `postgres://`/`postgresql://` to `postgresql+asyncpg://`, strips `sslmode` / `channel_binding` query args incompatible with `asyncpg`, and configures `ssl.create_default_context()`. **PostgreSQL handshake: `NOT TESTED`**.
- **Additive Schema Migration ([init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py)):** Uses PG `pg_advisory_lock(73019499)` + per-column savepoints (`begin_nested()`) so missing `ALTER TABLE` columns migrate safely without aborting transactions; existing product prices/names/`is_active` flags are never reset on startup (`test_bug7`). **PostgreSQL startup: `NOT TESTED`**.
- **Partial Indexes:** `uq_payments_order_simulated_success`, `uq_users_active_registered_email_lower` (conditional `is_active` & `is_guest` SQL dialect branch), `uq_inventory_audit_idempotency_key`. **Live PG index verification (`\di+`): `NOT TESTED`**.
- **Timezone Consistency Gap (`BUG-IND-011`, P2):** `TimestampMixin` uses `DateTime(timezone=True)` (`Order.created_at`) whereas session/expiry timestamps use `utc_now_naive()` and `admin_service.py:854,946,951` compares `Order.created_at >= datetime.combine(date.today(), ...)` — verify exact PG day-boundary queries on live PostgreSQL before pilot.
