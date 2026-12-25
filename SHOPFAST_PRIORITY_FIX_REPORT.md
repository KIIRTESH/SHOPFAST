# SHOPFAST — Priority Bug Fix Report (`BUG-001` to `BUG-004`)

- **Branch:** `feat/counter-authority-sync` (base commit `a4dd90a`; Stage 1 uncommitted changes preserved)
- **Scope:** Only `BUG-001`, `BUG-002`, `BUG-003`, and `BUG-004` from [SHOPFAST_CHROME_QA_AUDIT_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_CHROME_QA_AUDIT_REPORT.md). Stage 2 was not started. No commit, push, merge, or deploy was performed.
- **UI/UX changes:** None. Zero files in `frontend/` were modified.

---

## Summary Table

| Bug | Severity | Status | Before | After |
|---|---|---|---|---|
| **BUG-001** | P1 | Fixed (SQLite verified; PostgreSQL NOT live-tested) | 10 concurrent `POST /api/v1/carts/{id}/items` stalled SQLite (>41s `ReadTimeout`) or returned 10× `200` with `actual_qty: 2` | 10/10 return `200`, `actual_qty: 10`, `row_count: 1`, no stall |
| **BUG-002** | P1 | Fixed (token log leak also fixed) | `WS /api/v1/ws/cart/{cart_id}` returned HTTP `403`; raw `?token=` logged in Uvicorn access logs | Owner & `store_admin` connect and receive `CART_UPDATED`; unauthorized rejected with `1008`/`403`; Uvicorn logs show `token=[REDACTED]` |
| **BUG-003** | P2 | Fixed | `POST /api/v1/carts/{id}/items` coerced `quantity: 0` and `-5` to `+1` (`200 OK`) | `0`, negative, float, string, bool, and `null` return `422` without mutating cart |
| **BUG-004** | P2 | Fixed (`NaN`/`Infinity` `500 → 422` crash also fixed) | `POST /api/v1/admin/products` accepted `price: 0.0` (`201 Created`) | `0`, negative, missing, `"abc"`, `bool`, `null`, `NaN`, and `Infinity` return `422` on create & update |

---

## BUG-001: Concurrent Cart Updates (`POST /api/v1/carts/{id}/items`)

- **Original behavior (from `SHOPFAST_CHROME_QA_AUDIT_REPORT.md`):** Ten concurrent `POST /api/v1/carts/{id}/items` requests (`qty=1`) stalled SQLite for >41s (`ReadTimeout`) on run 1 and returned 10× `200 OK` with `actual_qty: 2` instead of `10` (8 lost updates) on run 2.
- **Root cause:** Read-modify-write race in [carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py) with no SQLite write serialization, no atomic `UPDATE ... RETURNING`, and no savepoint/`IntegrityError` recovery on cart or item creation.
- **Files modified:**
  - [backend/app/api/v1/endpoints/carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py)
- **Exact fix implemented:**
  - Added per-event-loop SQLite write serialization via `_sqlite_cart_locks` (`weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]`) and `_cart_lock(db)` (returns `nullcontext()` on non-SQLite backends). Per-event-loop locking prevents `asyncio.Lock` cross-loop errors under pytest/`TestClient` while serializing concurrent coroutines in a single Uvicorn worker.
  - Added `_ensure_cart_for_mutation(db, cart_id, user)`: uses `SELECT ... FOR UPDATE` on PostgreSQL and inserts missing `Cart` rows inside a `db.begin_nested()` savepoint with `IntegrityError` retry.
  - Replaced read-modify-write in `add_item_to_cart` with an atomic conditional `UPDATE cart_items SET quantity = quantity + :qty, unit_price = :price, product_name = :name WHERE cart_id = ... AND product_barcode = ... AND (quantity + :qty) <= :stock RETURNING quantity`.
  - When no row is updated, checks whether the item already exists (returning `400` for insufficient stock) or inserts inside `db.begin_nested()` and retries the atomic `UPDATE` on `IntegrityError`.
  - Wrapped `try/except` rollback handling *inside* `async with _cart_lock(db):` on `POST`, `PATCH`, `DELETE` item, and `DELETE` clear so SQLite releases locks before the next waiter runs; returns `409` on uncaught `IntegrityError` and `503` on `SQLAlchemyError`.
  - Used `set_committed_value(cart, "items", items)` in `_load_cart_items_read` to prevent SQLAlchemy post-commit `MissingGreenlet` lazy reloads.
- **Tests added ([test_priority_fixes.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_priority_fixes.py)):**
  - `test_bug001_concurrent_add_same_product_no_lost_updates` (10 simultaneous adds, `quantity == 10`, `len(items) == 1`)
  - `test_bug001_concurrent_add_different_products` (5 simultaneous distinct products on fresh cart)
  - `test_bug001_concurrent_patch_quantity_updates` (6 simultaneous `PATCH` requests)
  - `test_bug001_integrity_conflict_recovers_with_atomic_increment` (forces miss past initial `UPDATE`/`SELECT` onto an existing row so `INSERT` savepoint triggers real `IntegrityError` and retries atomic `UPDATE`)
  - `test_bug001_stock_limit_and_rollback_under_concurrency` (5 simultaneous adds against `stock_qty = 3` → 3× `200`, 2× `400`, final qty `3`; over-stock add leaves qty `3`)
  - `test_bug001_sqlalchemy_error_returns_503_and_rolls_back`
- **Tests executed:** Focused pytest (`12 passed`), full backend pytest (`130 passed`), live `scanner-bench/backend_qa_checks.py`.
- **Before / after:**
  - Before: `ReadTimeout` (>41s) or 10× `200` with `actual_qty: 2`
  - After: `statuses: [200, 200, 200, 200, 200, 200, 200, 200, 200, 200]`, `expected_qty: 10`, `actual_qty: 10`, `row_count: 1`
- **Remaining limitations:**
  - SQLite serialization is per process/event loop (not multi-worker safe).
  - PostgreSQL (`SELECT ... FOR UPDATE` and concurrent savepoint behavior) is implemented in code but **not live-tested here** because no PostgreSQL instance or Docker daemon is available in this environment.
  - Note: `orders.py` still uses a module-level `_sqlite_counter_lock` (Stage 1, out of scope here).

---

## BUG-002: Missing Authorized Cart WebSocket Endpoint (+ Token Log Redaction)

- **Original behavior:** `_broadcast_cart_update()` in `carts.py` sent `CART_UPDATED` events to `cart:{cart_id}`, but `ws.py` had no `/ws/cart/{cart_id}` handler, so even the cart owner received HTTP `403`. Additionally, raw WebSocket session tokens (`?token=...`) appeared in Uvicorn access logs (`BUG-010`).
- **Root cause:** Missing route and authorization helper in [ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py), and no query-string redaction filter on `uvicorn.access` / `uvicorn.error` in [main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py).
- **Files modified:**
  - [backend/app/api/v1/endpoints/ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py)
  - [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py)
- **Exact fix implemented:**
  - Added `_authorize_cart_ws(token, cart_id)`: allows `store_admin` or the authenticated cart owner (`cart.customer_identifier == user.username`); rejects anonymous, invalid/expired tokens, missing carts, other customers, and counter staff (`admin`/`staff`).
  - Added `@router.websocket("/ws/cart/{cart_id}")` and a `?cart_id=` branch in the unified `@router.websocket("/ws")` endpoint. Unauthorized connections close with `WS_1008_POLICY_VIOLATION` (HTTP `403` during handshake).
  - Existing global, admin, staff/counter, and order WebSocket endpoints remain unchanged. Disconnect cleanup continues via `ws_manager.disconnect()`; `active_channels[channel]` is a `set`, preventing duplicate registration of the same socket.
  - Added `_TokenRedactionFilter` in `main.py` attached to `uvicorn.access` and `uvicorn.error` to replace `token`, `access_token`, `secret`, and `key` query values with `[REDACTED]` in `record.msg`, tuple `args`, and dict `args`.
- **Tests added ([test_priority_fixes.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_priority_fixes.py)):**
  - `test_bug002_cart_ws_authorization_and_live_updates` (tests nonexistent cart, anon, bad token, other customer, counter staff `staff01`, `store_admin`, owner on both `/ws/cart/{id}` and `/ws?cart_id=`, `CART_UPDATED` on `POST`/`PATCH`/`DELETE`, disconnect cleanup `get_channel_count == 0`, and reconnect)
  - `test_bug002_token_redaction_filter` (tests tuple args, message string, and dict args)
- **Tests executed:** Focused pytest, full backend pytest, live `scanner-bench/backend_qa_checks.py` + inspection of [backend_qa_stderr.log](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/chrome-audit/backend_qa_stderr.log).
- **Before / after:**
  - Before: `cart_channel_with_owner_token` → HTTP `403`; raw tokens visible in Uvicorn stderr logs.
  - After: `cart_channel_with_owner_token` → `{"connected": true, "reply": "{\"event\":\"pong\"}"}`; unauthorized channels remain HTTP `403`; stderr logs show `WebSocket /api/v1/ws/cart/...?token=[REDACTED]`, and `grep` for `token=[0-9a-f]{16,}` returned `NO_RAW_TOKENS`.
- **Remaining limitations:**
  - Staff cannot subscribe to arbitrary customer carts (by design for counter/privacy isolation); Stage 4/7 will define authorized counter-linked cart visibility if requested later.
  - WebSocket tokens are still passed via query string (standard browser WebSocket limitation); log redaction prevents them from persisting in Uvicorn logs, though external reverse proxies should also strip query strings from access logs.

---

## BUG-003: Invalid Cart Quantities Coerced to `+1`

- **Original behavior:** `POST /api/v1/carts/{id}/items` with `quantity: -5` or `quantity: 0` returned `200 OK` and added `+1` item.
- **Root cause:** `CartItemCreate.quantity` lacked a positive bound and `carts.py` ran `qty_to_add = max(1, payload.quantity)`.
- **Files modified:**
  - [backend/app/schemas/cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py)
  - [backend/app/api/v1/endpoints/carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py)
- **Exact fix implemented:**
  - Updated `CartItemCreate.quantity` to `StrictInt = Field(default=1, gt=0)`.
  - Updated `CartItemUpdate.quantity` to `StrictInt = Field(..., ge=0)`.
  - Removed `max(1, payload.quantity)` coercion in `add_item_to_cart` and added explicit defense-in-depth guards (`payload.quantity <= 0` → `400` on `POST`; `payload.quantity < 0` → `400` on `PATCH`).
  - **Intentional UI compatibility note:** `CartItemUpdate` keeps `ge=0` because [frontend/index.html:5856](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html#L5856) intentionally sends `PATCH /api/v1/carts/{id}/items/{barcode}` with `{"quantity": 0}` to delete an item when tapping `-` at quantity `1`. Negative numbers, floats, strings, booleans, and `null` are rejected with `422` on both `POST` and `PATCH`.
- **Tests added ([test_priority_fixes.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_priority_fixes.py)):**
  - `test_bug003_post_cart_rejects_invalid_quantities` (`0, -1, -5, 1.5, "2", True, False, None` → `422`; cart stays empty; valid `2` → `200`)
  - `test_bug003_patch_cart_rejects_negative_and_invalid_types_allows_zero_delete` (`-1, -5, 1.5, "2", True, False, None` → `422`; `0` deletes item → `200`)
- **Tests executed:** Focused pytest, full backend pytest, live `scanner-bench/backend_qa_checks.py`.
- **Before / after:**
  - Before: `negative_qty_status: 200`, `zero_qty_status: 200` (coerced to `+1`).
  - After: `negative_qty_status: 422`, `zero_qty_status: 422` (`"Input should be greater than 0"`).
- **Remaining limitations:** None for `BUG-003`.

---

## BUG-004: Zero-Price / Invalid-Price Products Accepted

- **Original behavior:** `POST /api/v1/admin/products` accepted `price: 0.0` (`201 Created`). Additionally, sending raw JSON `NaN`/`Infinity` caused FastAPI's default validation handler to raise `ValueError: Out of range float values are not JSON compliant: nan` (HTTP `500`).
- **Root cause:** `AdminProductCreateRequest.price` and `AdminProductUpdateRequest.price` used `ge=0.0` (allowing zero) with no boolean rejection; `ProductCreate` inherited unconstrained `ProductBase.price`. Python's `json.loads` parses non-standard `NaN`/`Infinity`, which broke FastAPI's default error serializer.
- **Files modified:**
  - [backend/app/schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py)
  - [backend/app/schemas/product.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/product.py)
  - [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py)
- **Exact fix implemented:**
  - Set `price: float = Field(..., gt=0.0, allow_inf_nan=False)` on `AdminProductCreateRequest` and `ProductCreate`, and `Optional[float] = Field(default=None, gt=0.0, allow_inf_nan=False)` on `AdminProductUpdateRequest`.
  - Added `@field_validator("price", mode="before")` rejecting `bool` values (`True`/`False`) so booleans are not coerced to `1.0`/`0.0`. `ProductRead` was intentionally left unconstrained so existing DB rows still serialize cleanly.
  - Added `safe_validation_exception_handler` in `main.py` using `_json_safe` + `jsonable_encoder` to stringify non-finite floats in `RequestValidationError.errors()`, returning `422` instead of crashing with `500`.
- **Tests added ([test_priority_fixes.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_priority_fixes.py)):**
  - `test_bug004_admin_create_and_update_reject_invalid_prices` (tests `0, 0.0, -0.01, -50.0, "abc", True, False, None`, raw `NaN`, `Infinity`, missing `price`, verifies zero rows saved in DB, validates positive create/update)
  - `test_bug004_products_post_rejects_invalid_prices` (same validation matrix on `POST /api/v1/products`)
- **Tests executed:** Focused pytest, full backend pytest, live `scanner-bench/backend_qa_checks.py`.
- **Before / after:**
  - Before: `POST /api/v1/admin/products` with `price: 0.0` returned `201 Created`; raw `NaN`/`Infinity` returned `500`.
  - After: `negative_price_status: 422`, `zero_price_status: 422`, raw `NaN`/`Infinity`/missing/`bool`/`"abc"`/`null` all return `422`; valid positive prices succeed (`201`/`200`).
- **Remaining limitations:** Existing numeric string coercion (e.g., `"19.50"`) is still accepted by Pydantic non-strict `float`; only non-numeric strings (`"abc"`), booleans, `null`, `NaN`/`Infinity`, and `<= 0` are rejected. Pre-existing DB rows were not altered.

---

## Test Suite & Regression Results

### Automated Backend Tests (SQLite)
- **Focused suite:** `DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_prio_unit.db ../.venv/bin/python -m pytest tests/test_priority_fixes.py -v`
  - Result: **`12 passed, 14 warnings in 3.31s`**
- **Full suite:** `DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_prio_full.db ../.venv/bin/python -m pytest -q`
  - Result: **`130 passed, 16 warnings in 32.20s`** (0 failed, 0 skipped; 118 pre-existing tests + 12 new tests)
- **Existing functionality regressed?** **No.** All 118 prior tests pass unchanged, including Stage 1 counter-assignment authority and concurrent checkout tests.

### Live Backend QA Script (`scanner-bench/backend_qa_checks.py`, Uvicorn + SQLite)
- `risk5_concurrent_cart_add`: 10/10 returned `200`, `actual_qty: 10`, `row_count: 1`.
- `cart_negative`: `negative_qty_status: 422`, `zero_qty_status: 422`, `over_stock_status: 400`, `other_customer_cart_access: 403`.
- `admin_product_validation`: `negative_price_status: 422`, `zero_price_status: 422`, `duplicate_barcode_status: 400`.
- `risk4_websockets`: `cart_channel_with_owner_token` connected (`{"event":"pong"}`); `anon_store_overview`, `anon_admin`, `staff01_admin_ws`, `staff01_counter03_ws`, `other_user_order_ws` all rejected with HTTP `403`.
- `orders_and_risks`: `risk1_preferred_counter_ignored: true`, `risk3_concurrent_6_large_orders: {"04": 2, "02": 2, "01": 2}`, `risk3_concurrent_errors: []`.
- Log redaction: `grep -nE "token=[0-9a-f]{16,}"` on `backend_qa_stderr.log` and `server_startup_excerpt.log` printed `NO_RAW_TOKENS`.
- Out-of-scope audit items remain untouched as expected (`invalid_cart_id_checkout_status: 201`, `admin_customers_status: 404`, `admin_sessions_status: 404`, `staff_carts_status: 404`).

### Chrome End-to-End Regression (`scanner-bench/chrome_qa_audit.js`, Chromium `161.0.8219.4`)
- **Result:** **Passed** (`exit 0`, run outside sandbox because `html5-qrcode` loads from CDN).
- **Flow verified:**
  - Landing page desktop (`1440×900`) & mobile (`390×844`): `0px` overflow.
  - Customer registration, no staff/admin link leak, live fake-camera scan of Barcode A (`8901058003765`) & Barcode B (`8902519009807`), manual unknown (`0000000000000`) & valid (`8901719128608`) entry, camera stop on leaving scanner (`videosAfterLeavingScanner: 0`).
  - Cart `+1` quantity update, delete item, full page reload persistence (`serverTotals.grandTotal: 212.85`, matching checkout order total `212.85`).
  - Demo Payment checkout created `#FS-504ACC` assigned to Counter `03`.
  - Staff `staff03` wrong-PIN error (`401`), login, order visibility, lookup, discrepancy (`UNEXPECTED_ITEM`), rescan all items (`ALL_CLEARED`), complete (`CLEARED`).
  - Customer history and Admin transactions both showed `#FS-504ACC` as `CLEARED`.
  - Responsive sweep (`1440×900`, `1366×768`, `768×1024`, `390×844`, `360×800`) across customer home, customer cart, staff dashboard, and admin overview: **`0px` horizontal overflow** on every cell.
  - `pageErrors: []`. Console errors were only the 2 intentional negative tests (`404` unknown barcode `0000000000000`, `401` wrong staff PIN).
- **UI/UX unchanged?** **Yes.** Visually spot-checked [01_customer_home.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/chrome-audit/end-to-end/01_customer_home.png), [03_customer_cart_before_reload.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/chrome-audit/end-to-end/03_customer_cart_before_reload.png), and [07_admin_overview.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/chrome-audit/end-to-end/07_admin_overview.png); layout, colors, spacing, and components match the prior baseline.

---

## Database Verification Matrix

- **SQLite tested?** **Yes** — pytest (isolated `/tmp` DBs), live Uvicorn (`backend_qa_checks.py`), and Playwright Chromium (`chrome_qa_audit.js`).
- **PostgreSQL tested?** **No** — no `psql`, local PostgreSQL server, or Docker daemon is available in this workspace. PostgreSQL row-locking (`SELECT ... FOR UPDATE`) and savepoint conflict handling must be verified against a real PostgreSQL instance (e.g., Neon/Render) before production rollout.
- **Physical mobile devices tested?** **No** (unchanged from prior audit; scanner frontend code was not modified).

---

## Modified Files (This Task Only)

- [backend/app/api/v1/endpoints/carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py)
- [backend/app/api/v1/endpoints/ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py)
- [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py)
- [backend/app/schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py)
- [backend/app/schemas/cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py)
- [backend/app/schemas/product.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/product.py)
- [backend/tests/test_priority_fixes.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_priority_fixes.py) (new)
- [SHOPFAST_PRIORITY_FIX_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_PRIORITY_FIX_REPORT.md) (new)

*(All Stage 1 uncommitted modifications and `docs/archive/` moves remain intact on `feat/counter-authority-sync`.)*

---

## Ready for Review

Stopping here as requested—no Stage 2 work started, and nothing committed, pushed, merged, or deployed. Waiting for your review before proceeding.
