# SHOPFAST — Stage 2 Intelligent Orchestration Engine & Live Counter Management Report

- **Branch:** `feat/counter-authority-sync` (base commit `a4dd90ae78100e783c12fb3fc5b2fdc054ddf9b4`, tracking `origin-ssh/main`)
- **Theme / Brand:** Original ShopFast palette, typography, logo, scanner screen, and layout preserved unchanged.
- **Infrastructure:** No Redis, Celery, or extra dependencies added. Single-store FastAPI + SQLAlchemy architecture preserved.
- **Git / Deploy:** Nothing committed, pushed, merged, or deployed. Stage 3 not started.

---

## 1. Initial Git Status

- Preserved all prior staged `docs/archive/` renames, Stage 1 counter-authority edits, `BUG-001`–`BUG-004` priority fixes, Demo Payment implementation, and QA reports/evidence.
- HEAD stayed at `a4dd90a` (no merge, rebase, reset, or cleanup performed).

---

## 2–3. Architecture Assessment & Existing Orchestration Behavior

Before Stage 2:
- `Counter` only had `is_active: bool` and `max_queue_capacity` (no `ACTIVE/BUSY/PAUSED/OFFLINE/MAINTENANCE` state, no `max_active_orders`, no `last_activity_at`).
- `User` had no staff `availability_status` or `last_seen_at` heartbeat.
- Allocation lived inside `orders.py:_assign_counter()` with simple count load; no persistent assignment audit log (`order_assignment_logs`), no admin manual assign/reassign, no staff accept endpoint, no aging-fair DB queue, and no stock reservation expiry for abandoned `PENDING` orders.
- Audit bugs reviewed:
  - **`BUG-008` (nonexistent `cart_id` accepted on checkout):** Fixed in Stage 2 (`orders.py` validates `cart_id` existence and ownership → `400`/`403`).
  - **`BUG-006` (empty `#scannerFeedbackText` on unknown manual barcode):** Not modified in Stage 2 (isolated scanner UI polish — kept for Stage 3).
  - **`BUG-009` (`/admin/customers`, `/admin/sessions`, `/staff/carts` → `404`):** Outside Stage 2 orchestration scope — deferred to Stage 3.

---

## 4–6. New Allocation Algorithm, Workload & Counter Eligibility

Implemented in [orchestration_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/orchestration_service.py) (reused by `orders.py`, `payments.py`, `staff.py`, `admin.py`, and `main.py` maintenance loop).

- **Deterministic Eligibility (`get_eligible_counters`):**
  1. `Counter.is_active == True` and `operational_status in ("ACTIVE", "BUSY")` (`PAUSED`, `OFFLINE`, `MAINTENANCE` excluded).
  2. Express lane rule: if `is_express == True` and `total_units > EXPRESS_LANE_MAX_ITEMS (5)`, excluded.
  3. Staff coverage: active assigned staff must include at least one user with `availability_status in ("AVAILABLE", "BUSY")`; if all staff covering a counter are `BREAK`/`OFFLINE` (or inactive), counter is excluded. When `REQUIRE_EXPLICIT_STAFF_HEARTBEAT = True`, also requires `last_seen_at` within `STAFF_HEARTBEAT_TIMEOUT_SECONDS (180s)`.
  4. Capacity: `active_orders_count < max_active_orders` (default `15`, matching `max_queue_capacity`; configurable per counter).
- **Authoritative Workload (`get_counter_workload`):**
  - Includes **only** `payment_status in ("PAID", "SIMULATED_SUCCESS")`, `is_verified_by_cashier == False`, `verification_status not in ("CANCELLED", "CLEARED")`. Never counts cancelled, refunded, unpaid, or cleared orders.
  - Order effort = `total_units * BASE_ITEM_SCAN_SECONDS (2.5) + 10.0`.
  - Counter workload effort = `sum(order_effort / max(0.5, avg_scan_speed_factor))`.
- **Deterministic Scoring Formula (lowest wins; not AI):**
  - `score = round(active_effort_sec + incoming_effort_sec / speed + capacity_penalty + express_adjustment, 2)`
  - `capacity_penalty = 50.0` when `active_orders_count >= max_active_orders - 1`, else `0.0`.
  - `express_adjustment = -5.0` when `is_express and total_units <= EXPRESS_LANE_MAX_ITEMS`, else `0.0`.
  - Tie-break: `(score, active_orders_count, counter_number)`.
- **No eligible counter:** Paid order stays `UNASSIGNED` (never lost, never assigned to an inactive counter), logs `UNASSIGNED` in `order_assignment_logs`, emits `ORDER_UNASSIGNED` + `UNASSIGNED_ORDER_ALERT` to `admin`, and automatically retries when a counter becomes `ACTIVE`, staff becomes `AVAILABLE`, an order clears, or recovery runs.

---

## 7. Staff Availability Model

- Added `availability_status` (`AVAILABLE`, `BUSY`, `BREAK`, `OFFLINE`) and `last_seen_at` on `User` ([user.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/user.py)).
- Endpoints ([staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py)): `PATCH /api/v1/staff/availability`, `POST /api/v1/staff/heartbeat`, `POST /api/v1/staff/orders/{order_number}/accept`.
- Setting `BREAK` or `OFFLINE` excludes the staff member from covering new orders; setting `AVAILABLE` flushes and runs `recover_unassigned_orders()`.
- Note: `REQUIRE_EXPLICIT_STAFF_HEARTBEAT` defaults to `False` so deployments/tests without active background heartbeats still function; enable it in env for strict disconnect-based exclusion.

---

## 8. Queue Priority & Fairness Model

- Persistent DB-backed queue via `GET /api/v1/staff/queue` (counter-scoped) and `GET /api/v1/admin/orchestration/queue` (store-wide).
- `priority_score = round(waiting_minutes * QUEUE_AGING_WEIGHT_PER_MIN (2.0) + (1 / max(1, units)) * QUEUE_SMALL_ORDER_BONUS (3.0), 2)`.
- Fast small orders get an initial bump (`+3.0` for 1 item), while every `1.5` minutes of waiting adds `+3.0` to any large order so neither large nor small orders starve. Every entry returns `priority_reason` explaining its rank.

---

## 9. Manual Assignment, Reassignment & Audit Trail

- `POST /api/v1/admin/orders/{order_number}/assign` & `/reassign` (`require_store_admin` only; `403` for customers and staff).
- Requires non-empty `reason` (`min_length=3`). Rejects unpaid, `CLEARED`, `CANCELLED`, or `REFUNDED` orders, unavailable counters, same-counter no-ops, and full-capacity counters.
- Records immutable rows in `order_assignment_logs` ([assignment_log.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/assignment_log.py)), inspectable via `GET /api/v1/admin/orders/{order_number}/assignments`.
- Emits `ORDER_REASSIGNED` (or `ORDER_ASSIGNED`) to `admin`, `order:{n}`, old `counter:{old}`, and new `counter:{new}`.

---

## 10. Timeout, Recovery & Stock Reservation Expiry

- **Stale / unavailable counter recovery (`recover_stale_orders`):** Reassigns unstarted `PENDING` unaccepted orders stranded on `PAUSED`/`OFFLINE`/`MAINTENANCE` counters or older than `ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS (300s)`. **Never** steals actively verified `IN_PROGRESS`, `FLAGGED`, `CLEARED`, or `CANCELLED` orders.
- **Stock reservation expiry (`expire_stale_reservations`):**
  - `POST /api/v1/orders` (`defer_payment=true`) sets `stock_reserved_at` and `reservation_expires_at = now + 15 min`.
  - `POST /api/v1/orders/{n}/pay` clears `reservation_expires_at = None` (paid orders never expire) and rejects paying expired/released orders (`400`).
  - Expiry restores `Product.stock_qty` only where `stock_released_at IS NULL`, sets `stock_released_at = now`, `payment_status = "FAILED"`, `verification_status = "CANCELLED"`, and broadcasts `STOCK_UPDATED`. `refund_transaction` also checks/sets `stock_released_at` so refund + expiry can never double-restore stock.
- **Execution mechanism:** Triggered automatically on counter activation, staff availability recovery, order completion, admin `POST /api/v1/admin/orchestration/recover`, and a lightweight `60s` `asyncio` task in `main.py` lifespan (disabled when `ENVIRONMENT` is `test`/`testing`).

---

## 11. Concurrency Fix Found During Chrome Testing

- During the 5-customer simultaneous Chrome demo, `POST /api/v1/orders` hit SQLite `500`/`503` contention because `UPDATE products` ran **outside** `get_counter_lock(db)` while `/pay` held `_payment_lock` + `get_counter_lock`.
- Fixed in [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) by wrapping the entire write section (stock decrement, counter assignment, order/payment/item inserts, cart validation/close, and commit/rollback) inside `get_counter_lock(db)`. Lock order is strictly `_payment_lock → get_counter_lock`, preventing deadlocks on SQLite.
- Also fixed an `autoflush=False` bug in [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) and [staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py) by calling `await db.flush()` before `recover_unassigned_orders(db)`.

---

## 12. Database Schema & Migrations

Additive only ([init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py), checked via `inspect` + `begin_nested()`):
- `counters`: `operational_status VARCHAR(24) DEFAULT 'ACTIVE'`, `max_active_orders INTEGER DEFAULT 15`, `last_activity_at`.
- `users`: `availability_status VARCHAR(24) DEFAULT 'AVAILABLE'`, `last_seen_at`.
- `orders`: `assigned_at`, `accepted_at`, `stock_reserved_at`, `reservation_expires_at`, `stock_released_at`, `assignment_reason`.
- New table `order_assignment_logs`: `id`, `order_id`, `order_number`, `from_counter_number`, `to_counter_number`, `action`, `reason`, `performed_by_user_id`, `performed_by_username`, timestamps.
- Verified on a synthetic legacy SQLite DB: **`S2_MIGRATION_OK ('01', 1, 'ACTIVE', 5)`** (existing rows preserved; schema default subsequently raised to `15`).

---

## 13. PostgreSQL Concurrency Status

- **Live PostgreSQL tested?** **No** — no `psql`, PostgreSQL service, or Docker daemon is available locally.
- Code paths for PostgreSQL (`pg_advisory_xact_lock(73019421)`, `SELECT ... FOR UPDATE`, partial unique index `uq_payments_order_simulated_success`, `TIMESTAMP` without tzinfo via `utc_now_naive()`) are implemented, **not** live-verified.

---

## 14. WebSocket Events

Published strictly after DB commit to authorized channels (`admin`, `order:{n}`, `counter:{cn}`):
- `COUNTER_STATUS_CHANGED`, `COUNTER_CAPACITY_CHANGED`, `STAFF_AVAILABILITY_CHANGED`
- `ORDER_QUEUED`, `ORDER_ASSIGNED`, `COUNTER_ASSIGNED`, `ORDER_ACCEPTED`, `ORDER_REASSIGNED`, `ORDER_UNASSIGNED`, `UNASSIGNED_ORDER_ALERT`
- `VERIFICATION_STARTED`, `VERIFICATION_PROGRESS`, `ORDER_FLAGGED`, `ORDER_CLEARED_RELEASED`, `TRANSACTION_UPDATED`
- `PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED`, `STOCK_UPDATED` (catalog only), `CART_UPDATED`
- Clients re-fetch REST state on reconnect; raw `?token=` values remain scrubbed (`rawTokenLeakInServerLog: false`).

---

## 15–17. Portal Changes (Existing Theme Preserved)

- **Staff ([staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html)):** Added sidebar availability selector (`AVAILABLE`/`BUSY`/`BREAK`/`OFFLINE`), persistent priority queue cards with waiting time/effort/priority reason + **Accept** / **Open** actions, live `ORDER_REASSIGNED`/`ORDER_UNASSIGNED`/`ORDER_ACCEPTED`/`STAFF_AVAILABILITY_CHANGED` handling, and replaced static cleared-card `CONFIRMED ₹PAID` with dynamic `${order.payment_mode} · ${order.payment_status}`.
- **Admin ([admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html)):** Enhanced `tab-counters` with orchestration status strip, **Unassigned Paid Orders** recovery panel (assign with reason), **Run Recovery** button, per-counter `operational_status` dropdown + `max_active_orders` editor + `Waiting / In Verif / Flag` + `Workload / Capacity` + assigned staff availability; added **Manual Reassign Counter** and **Assignment History** audit timeline inside Transaction Details modal.
- **Customer ([index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html)):** Added live handling for `ORDER_REASSIGNED`, `ORDER_UNASSIGNED` (`"Waiting for an available counter — please stay nearby."`), and `ORDER_ACCEPTED` (never displays fake counter numbers).

---

## 18. Automated Test Results

- **Inline JS syntax (`node --check`):**
  - `OK frontend/index.html 4 inline scripts`
  - `OK frontend/staff.html 5 inline scripts`
  - `OK frontend/admin.html 3 inline scripts`
- **New test file ([test_stage2_orchestration.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage2_orchestration.py)):** 7 tests covering statuses (`PAUSED`/`OFFLINE`/`MAINTENANCE`), capacity `1/1`, staff `BREAK`/`AVAILABLE`, manual assign/reassign + auth + required reason + audit log + `CLEARED` block, unassigned recovery + counter pause migration, stock reservation expiry idempotency + paid never expires, queue aging fairness + `BUG-008` invalid `cart_id` `400`, 5 concurrent payments, and `ORDER_REASSIGNED` WS delivery to old + new counters.
- **Existing tests updated (no assertions weakened):**
  - [test_counter_assignment_authority.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_counter_assignment_authority.py): large idle order picks `02` (speed factor `1.1 > 1.0 > 0.95`).
  - [test_demo_payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_demo_payments.py): WS event assertions updated for `ORDER_ASSIGNED` + `ORDER_QUEUED` and dynamic counter routing.
- **Full backend suite (SQLite):**
  - Command: `DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_s2_full3.db ../.venv/bin/python -m pytest -q`
  - Result: **`146 passed, 21 warnings in 83.48s (0:01:23)`** (0 failed, 0 skipped).

---

## 19–20. Chrome Demonstration Results (`Chromium 161.0.8219.4`)

Script: `scanner-bench/stage2_chrome_demo.js` (isolated SQLite DB on port `8024`, run outside sandbox so CDN fonts/scripts load cleanly).

- **5 concurrent customers + 2 active express counters (`03`, `07`, cap `2` each):**
  - `uniqueOrderCount: 5`, `uniquePaymentRefCount: 5`
  - `counterCounts: {"03": 2, "07": 2, "UNASSIGNED": 1}` (`#FS-D0FC8D` safely preserved as `UNASSIGNED`)
- **Staff isolation:** Counter `07` accessing Counter `03` order returned `400`.
- **Recovery:** Re-opening Counter `01` automatically recovered `#FS-D0FC8D` (`unassignedAfterRecoverCount: 0`).
- **Manual reassignment:** Admin reassigned `#FS-07BF7C` from `07 → 04` (`status: 200`) with reason `"Chrome demo load shift"`; audit modal showed both `AUTO_ASSIGNED` and `REASSIGNED`.
- **Discrepancy & live customer notice:** Unexpected scan flagged on Counter `03` pushed live to customer (`verif: "FLAGGED"`, `"Staff assistance required — please see the cashier at your counter."`).
- **Completion & reload persistence:** All 5 orders cleared and verified after full reload (`allFiveCustomersClearedAfterReload: [true, true, true, true, true]`).
- **Responsive overflow (`scrollWidth - clientWidth`):**

| Viewport | Customer | Staff | Admin |
|---|---:|---:|---:|
| `1440×900` | `0px` | `0px` | `0px` |
| `1366×768` | `0px` | `0px` | `0px` |
| `768×1024` | `0px` | `0px` | `0px` |
| `390×844` | `0px` | `0px` | `0px` |
| `360×800` | `0px` | `0px` | `0px` |

- **Errors & logs:** `consoleErrors: []`, `pageErrors: []`, `failedRequests: []`, `rawTokenLeakInServerLog: false`.

### Screenshots ([docs/qa/stage2-orchestration/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/))
- [01_staff03_queue_dashboard.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/01_staff03_queue_dashboard.png)
- [02_admin_orchestration_unassigned.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/02_admin_orchestration_unassigned.png)
- [03_admin_orchestration_final.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/03_admin_orchestration_final.png)
- [04_admin_reassign_audit_modal.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/04_admin_reassign_audit_modal.png)
- [05_customer_final_cleared.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/05_customer_final_cleared.png)
- [results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage2-orchestration/results.json)

---

## 21–24. Known Issues, Security, Hardware Tests & Stage 3

- **Known issues / deferred:**
  - `BUG-006` (scanner manual unknown barcode feedback text) and `BUG-009` (`/admin/customers`, `/admin/sessions`, `/staff/carts`) remain deferred.
  - `staff.html` header pill when idle before selecting an order still shows `Payment ₹PAID ✓` (minor cosmetic, untouched).
  - `REQUIRE_EXPLICIT_STAFF_HEARTBEAT` defaults to `False` (toggle `true` in production if strict disconnect exclusion is wanted; add a periodic UI heartbeat ping alongside it).
  - Single-process SQLite locks serialize within one worker only; PostgreSQL is required for multi-worker production.
- **Security review:** All admin orchestration endpoints enforce `require_store_admin`; staff endpoints enforce `require_staff` + `validate_counter_access`; reassign rejects missing reasons and `CLEARED`/`CANCELLED`/`REFUNDED`/unpaid orders; WebSocket events never leak tokens or private order data to `global`.
- **Remaining hardware / infra tests:** Real PostgreSQL concurrency (`SELECT ... FOR UPDATE`, `pg_advisory_xact_lock`, multi-worker recovery) and physical iPhone Safari / Android Chrome / Samsung Internet / PWA verification.
- **Recommended Stage 3:** Customer directory/profiles, guest-to-account linking, persistent active carts & abandoned-cart tracking (`BUG-009`), scanner unknown-barcode feedback (`BUG-006`), staff UI periodic heartbeat + strict heartbeat toggle, and live PostgreSQL staging verification — after owner review and explicit commit/push approval.

---

## Acceptance Checklist

- [x] Counter operational states (`ACTIVE`, `BUSY`, `PAUSED`, `OFFLINE`, `MAINTENANCE`) persisted & enforced.
- [x] Staff availability (`AVAILABLE`, `BUSY`, `BREAK`, `OFFLINE`) & heartbeat persisted & enforced.
- [x] Deterministic orchestration service (`orchestration_service.py`) with documented scoring formula.
- [x] Persistent DB queue with aging-fair priority & explanation strings.
- [x] Configurable counter capacity (`max_active_orders`) enforced.
- [x] Admin manual assign & reassign with required reason, auth guards, and `order_assignment_logs` audit trail.
- [x] Safe recovery of `UNASSIGNED` paid orders and unstarted stranded `PENDING` orders (never steals `IN_PROGRESS`).
- [x] Idempotent stock reservation expiry (paid orders never expire; single release guarded by `stock_released_at`).
- [x] `BUG-008` fixed (`cart_id` validated on checkout).
- [x] Event-driven post-commit WebSocket sync (`COUNTER_STATUS_CHANGED`, `STAFF_AVAILABILITY_CHANGED`, `ORDER_QUEUED`, `ORDER_ASSIGNED`, `ORDER_ACCEPTED`, `ORDER_FLAGGED`, `ORDER_REASSIGNED`, `ORDER_UNASSIGNED`, `COUNTER_CAPACITY_CHANGED`, `UNASSIGNED_ORDER_ALERT`, etc.).
- [x] All 146 backend tests passing (`0` failed).
- [x] 5-customer concurrent Chrome demonstration passing (`0` errors, `0px` overflow across all 5 viewports).
- [ ] Live PostgreSQL concurrency verification (not available locally — outstanding).
- [ ] Physical iPhone / Android device verification (outstanding).
