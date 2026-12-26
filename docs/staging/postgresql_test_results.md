# Stage 10 Live PostgreSQL Staging Validation Results

> **Environment Status:** **`NOT TESTED` against a live PostgreSQL server.**  
> **Reason:** Neither `psql`, `postgres`, `pg_dump`, `pg_restore`, nor `docker` is available in this container (`which psql pg_dump pg_restore postgres docker` returned non-zero / empty).  
> **Strict Honesty Policy:** SQLite test results (`174 passed`) are **never** presented as proof of live PostgreSQL execution.

---

## 1. Test Checklist Status (`PostgreSQL` vs Local `SQLite` Equivalence)

| Required PostgreSQL Check | Live PG Result | Code / SQLite Verification Evidence |
|---|---|---|
| Fresh empty PG database initialization (`init_db()`) | **`NOT TESTED`** | `init_db.py` uses portable SQLAlchemy DDL (`TIMESTAMP`, `begin_nested()` savepoints, `_pg_startup_lock()`). |
| Repeated initialization & repeated app startup | **`NOT TESTED`** | Idempotent checks verified on SQLite (`init_db()` twice); PG advisory lock path inspected in code (`pg_advisory_lock(73019499)`). |
| Existing PG database additive startup migration | **`NOT TESTED`** | Verified via legacy schema simulation on SQLite (`test_stage5_admin_and_audit.py`). |
| Full backend pytest suite against disposable PG DB | **`NOT TESTED`** | `174 passed` verified against SQLite (`task-2497`). |
| Partial unique index: `uq_users_active_registered_email_lower` | **`NOT TESTED`** | Partial PG/SQLite index DDL verified on SQLite (`WHERE is_active = 1` / `TRUE` syntax review needed per PG boolean `is_active = true` — **verify index creation explicitly on PG**!). |
| Partial unique index: `uq_inventory_audit_idempotency_key` | **`NOT TESTED`** | Verified idempotent adjustment behavior on SQLite (`test_stage6_inventory.py`). |
| Session creation, naive UTC `TIMESTAMP WITHOUT TIME ZONE`, expiry & auth | **`NOT TESTED`** | Fixed `S8-PG-001` (`auth.py`, `core/auth.py`, `admin.py`, `admin_service.py`) to avoid tz-aware/naive `asyncpg.DataError`; verify live on PG. |
| Concurrent stock reservation (`stock_qty >= qty` + `for_update`) | **`NOT TESTED`** | Sorted `product_barcode` locking + conditional SQL `UPDATE` + `.with_for_update()` path written for PG; tested concurrently on SQLite (`test_stage7_reliability.py`). |
| Concurrent payment vs reservation expiry (`returning(Order.id)`) | **`NOT TESTED`** | Single-winner conditional `UPDATE` verified on SQLite (`test_stage7_reliability.py`). |
| Concurrent inventory adjustment & reconcile (`409` during reserve) | **`NOT TESTED`** | Serialized in code via sorted locks / row lock; verified on SQLite (`test_stage6`/`stage7`). |
| Concurrent duplicate refund (`REFUND_RESTORED` written once) | **`NOT TESTED`** | Conditional `UPDATE ... WHERE payment_status IN ('SIMULATED_SUCCESS','PAID')` verified on SQLite (`test_stage7_reliability.py`). |
| Counter assignment concurrency & reassignment | **`NOT TESTED`** | PG advisory lock `pg_advisory_xact_lock(73019421)` in `orders.py`; multi-shopper assignment verified on SQLite & Chrome. |
| Transaction rollback behavior | **`NOT TESTED`** | Savepoint (`begin_nested`) & rollback semantics inspected; SQLite tests pass. |
| Multi-process startup contention (`--workers > 1`) | **`NOT TESTED`** | `_pg_startup_lock()` in `init_db.py` (`pg_advisory_lock(73019499)`) handles serialized schema init on PG cleanly (unverifiable without PG). |

---

## 2. Exact Staging PostgreSQL Execution Runbook (Run Before Store Pilot Opens)

Create a **disposable staging database** (never production!) and run:

```bash
export DATABASE_URL="postgresql+asyncpg://<USER>:<PASSWORD>@<STAGING_HOST>:5432/<STAGING_DB>?sslmode=require"
export ENVIRONMENT="production"
export ALLOW_DEFAULT_CREDENTIALS="false"
export ALLOW_COUNTER_OVERRIDE="false"
export REQUIRE_EXPLICIT_STAFF_HEARTBEAT="true"
export INITIAL_ADMIN_USERNAME="pilotadmin"
export INITIAL_ADMIN_PIN="<STRONG_NON_DEFAULT_PIN>"

cd /home/kiirtesh/SHOPFAST/shopfast/backend

# 1. Clean fresh schema init + repeat startup idempotency check
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"

# 2. Inspect PG tables, constraints & partial indexes (pay special attention to partial index boolean syntax on PG)
psql "$DATABASE_URL" -c "\dt" -c "\di+ uq_*"

# 3. Full pytest regression against STAGING PostgreSQL DB (never prod DB)
ENVIRONMENT=development ../.venv/bin/python -m pytest -q

# 4. Concurrent multi-worker PG boot check (start briefly & verify exit 0 without lock failure)
WEB_CONCURRENCY=1 ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8040 &
PID=$!; sleep 4; curl -fsS http://127.0.0.1:8040/health; kill $PID
```

> **Note to check specifically during PG staging Step 2:** Verify `uq_users_active_registered_email_lower` and `uq_inventory_audit_idempotency_key` exist in `\di+` and confirm `is_active = true` vs `1` compatibility on PostgreSQL `BOOLEAN` columns.
