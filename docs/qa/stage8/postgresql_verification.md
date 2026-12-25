# SHOPFAST — Stage 8 PostgreSQL Verification & Migration Strategy

> **PostgreSQL Server Status Locally:** **`NOT TESTED`** (neither `psql`, `postgres`, nor `docker` is installed in this workspace; SQLite results are **never** substituted as PostgreSQL proof).

---

## 1. PostgreSQL Compatibility Audit (Code-Verified)

| Check Area | Finding & Evidence | Status |
|---|---|---|
| **URL normalization & SSL (`asyncpg`)** | `normalize_async_database_url()` converts `postgres://` / `postgresql://` → `postgresql+asyncpg://`, strips unsupported `channel_binding`/`sslmode` from query string, passes `ssl=ssl.create_default_context()` via `build_connect_args()`. (`test_bug2` passed.) | **CodeVerified / PG NOT TESTED** |
| **`UserSession` naive `TIMESTAMP` fix (`S8-PG-001`)** | **Caught & Fixed in Stage 8:** `session_expires_at()`, `auth.py` `UserSession.created_at`, `admin.py` L792/996, `admin_service.py` L879, and `test_stage3_customer_accounts.py` L331 previously passed tz-aware `datetime.now(timezone.utc)` to `TIMESTAMP WITHOUT TIME ZONE` columns (`asyncpg.DataError` risk on PG). All converted to tz-naive UTC (`tzinfo=None`). | **Fixed / PG NOT TESTED** |
| **Additive DDL & Partial Indexes** | Zero `DATETIME` literals (`TIMESTAMP` on PG, `TEXT` on SQLite); columns checked via `inspect` and altered inside `begin_nested()` savepoints; partial unique indexes `uq_users_active_registered_email_lower` and `uq_inventory_audit_idempotency_key` use PG-valid syntax. | **CodeVerified / PG NOT TESTED** |
| **Concurrency & Deadlock Ordering** | Conditional atomic `UPDATE ... WHERE stock_qty >= qty` / `WHERE payment_status='PENDING' AND stock_released_at IS NULL RETURNING id` in `orders.py`, `payments.py`, `admin.py`, `orchestration_service.py`; PG `.with_for_update()` on stock/order writes; sorted `product_barcode` locking in `create_order()` and `import_products_csv()`. | **CodeVerified / PG NOT TESTED** |
| **Multi-worker Startup & Maintenance Locks** | `_pg_startup_lock()` (`pg_advisory_lock(73019499)`) in `init_db.py` and `pg_try_advisory_xact_lock(73019455)` in `main.py`. | **CodeVerified / PG NOT TESTED** |

## 2. Migration Strategy Evaluation (Alembic vs `init_db.py`)

- **Current state:** `init_db.py` uses `Base.metadata.create_all` + `inspect(sync_conn)` existence checks + `begin_nested()` savepoints + `_pg_startup_lock()` advisory lock. On Render's single-service `buildCommand: pip install -r requirements.txt` + `startCommand: uvicorn ...`, startup runs zero destructive drops and preserves existing records.
- **Decision for Stage 8:** **Keep `init_db.py` without adding `alembic` dependency prematurely**, matching strict rule #7 ("Do not introduce unnecessary dependencies") and avoiding breaking automated Render deploys until a dedicated pre-deploy command (`alembic upgrade head`) + staging DB are verified.
- **When to adopt Alembic:** Before any schema change involving column renames, type conversions, constraint drops, or non-trivial data backfills — generate initial baseline (`alembic stamp head` on existing staging PG after backup), then run `preDeployCommand: alembic upgrade head` in Render.

## 3. Mandatory Staging PostgreSQL Runbook (Execute Before Cutover)

```bash
export DATABASE_URL="postgresql+asyncpg://<USER>:<PASS>@<HOST>:5432/<STAGING_DB>?sslmode=require"
export ENVIRONMENT="production"
export INITIAL_ADMIN_USERNAME="storeadmin"
export INITIAL_ADMIN_PIN="<STRONG_PIN>"

cd backend
# Run twice to prove idempotent clean init & repeat startup
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"

# Run full pytest suite against a DISPOSABLE staging PostgreSQL DB (never prod!)
ENVIRONMENT=development ../.venv/bin/python -m pytest -q
```

Verify manually/automated against staging PG:
- Concurrent 5-buyer checkout for scarce `stock_qty = 2` (2 win, 3 `400`, never `< 0`).
- Concurrent `POST /orders/{n}/pay` vs `expire_stale_reservations()`.
- Concurrent duplicate `POST /admin/orders/{n}/refund` (`REFUND_RESTORED` written once).
- `POST /admin/products/{bc}/reconcile` rejected (`409`) during unpaid reservation.
- Multi-worker boot (`--workers 4`) succeeds cleanly without startup advisory lock collisions.
