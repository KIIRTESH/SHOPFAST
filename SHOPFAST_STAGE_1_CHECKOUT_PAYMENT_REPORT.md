# SHOPFAST — Stage 1 Checkout, Simulated Payment & Synchronization Report

- **Repository:** `https://github.com/KIIRTESH/SHOPFAST` (single-store, existing FastAPI + SQLAlchemy + plain HTML/CSS/JS stack)
- **Color theme & UI:** Original ShopFast palette, typography, components, and layout preserved unchanged.
- **Payment gateway:** None (simulation only — `DEMO` / `SIMULATED_SUCCESS`; zero real funds transferred).
- **Git / Deploy status:** Nothing committed, pushed, merged, or deployed. No Stage 2 work started.

---

## 1. Initial Branch and Git Status

- **Working directory:** `/home/kiirtesh/SHOPFAST/shopfast`
- **Branch:** `feat/counter-authority-sync`
- **HEAD commit:** `a4dd90ae78100e783c12fb3fc5b2fdc054ddf9b4` (`Merge pull request #2 from KIIRTESH/fix/ios-scanner`, tracking `origin-ssh/main`)
- **Other local branches:** `fix/ios-scanner` (`14b1d97`), `main` (`07067d0` — behind `origin-ssh/main` `a4dd90a`). Remote `main` (`a4dd90a`) does not include the local uncommitted Stage 1, `BUG-001`–`BUG-004`, or Demo Payment changes.
- **Pre-existing uncommitted work preserved:**
  - Staged renames (`git mv`): 3 audit `.md` files moved to `docs/archive/`.
  - Modified backend/test/frontend files from Stage 1 counter authority, `BUG-001`–`BUG-004` priority fixes, and the Demo Payment implementation.
  - Untracked reports/evidence/new modules: `SHOPFAST_CHROME_QA_AUDIT_REPORT.md`, `SHOPFAST_PRIORITY_FIX_REPORT.md`, `SHOPFAST_DEMO_PAYMENT_IMPLEMENTATION_REPORT.md`, `docs/qa/`, `payments.py`, `models/payment.py`, `schemas/payment.py`, `services/payment_events.py`, `test_counter_assignment_authority.py`, `test_priority_fixes.py`, `test_demo_payments.py`.

---

## 2. Existing Architecture Assessment (Gaps Found & Closed)

Before this pass, the local working tree already contained `BUG-001`–`BUG-004`, counter-assignment authority (`ALLOW_COUNTER_OVERRIDE = False`), and the two-step Demo Payment workflow (`137 passed`). Auditing against the Stage 1 orchestration directive identified **5 concrete gaps**, all fixed minimally:

1. **Counter assigned before payment succeeded:** `POST /api/v1/orders` (`defer_payment=true`) assigned a counter immediately, and `_assign_counter()` counted unpaid `PENDING` orders toward counter load.
2. **No safe `UNASSIGNED` fallback at payment time:** If all active counters closed before payment confirmation, no paid-order fallback alert existed.
3. **Discrepancy escalation was UI-only:** `staff.html:resolveDiscrepancy()` hid `#discrepancyCard` and showed a toast without calling `POST /api/v1/staff/verify/discrepancy-action` or broadcasting `ORDER_FLAGGED`.
4. **Customer lacked live `FLAGGED` / `COUNTER_ASSIGNED` feedback:** `index.html` did not handle `ORDER_FLAGGED` or `COUNTER_ASSIGNED` WebSocket events, and defaulted missing counter numbers to `'03'`.
5. **Admin analytics & counter-monitor gaps:** `AdminAnalyticsResponse` lacked `total_customers_count`, `active_carts_count`, `checkout_attempts_count`, `simulated_payments_count`, `in_progress_verifications_count`, and `unassigned_orders_count`; `admin.html:loadCountersMonitorData()` read non-existent `waiting_orders`/`avg_throughput` fields; Transaction Details modal omitted payment method and timestamp.

---

## 3. Files Changed (Cumulative Uncommitted Diff vs `a4dd90a`)

### Modified in This Pass
- [backend/app/api/v1/endpoints/orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) — per-event-loop `get_counter_lock(db)`; `_assign_counter()` counts `SETTLED_PAYMENT_STATUSES` only; `defer_payment=true` leaves `counter_id=None`, `assigned_counter_number="UNASSIGNED"` until payment succeeds.
- [backend/app/api/v1/endpoints/payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) — assigns active counter post-payment inside `_payment_lock` + `get_counter_lock`; keeps paid order as `UNASSIGNED` if no active counter exists (`503` caught safely).
- [backend/app/services/payment_events.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/payment_events.py) — emits `COUNTER_ASSIGNED` when assigned, or `UNASSIGNED_ORDER_ALERT` to `admin` when unassigned; never broadcasts to `counter:UNASSIGNED`.
- [backend/app/api/v1/endpoints/staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py) & [backend/app/api/v1/endpoints/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) — emit `ORDER_FLAGGED` + `TRANSACTION_UPDATED` on `SEND_TO_REGULAR_CHECKOUT`.
- [backend/app/schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py) & [backend/app/services/admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) — added `total_customers_count`, `active_carts_count`, `checkout_attempts_count`, `simulated_payments_count`, `in_progress_verifications_count`, and `unassigned_orders_count`.
- [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) — handles `COUNTER_ASSIGNED`, `ORDER_FLAGGED`, `UNASSIGNED` display (no bogus `'03'` fallback), and flagged banner in order detail.
- [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html) — wired `resolveDiscrepancy()` to `POST /api/v1/staff/verify/discrepancy-action`, stores `state.lastDiscrepancyBarcode`, handles `ORDER_FLAGGED`/`COUNTER_ASSIGNED`.
- [frontend/admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) — added compact operations summary strip (`Customers`, `Active Carts`, `Checkouts`, `Being Verified`, `Flagged`, `Unassigned Paid`), fixed `loadCountersMonitorData()` field names (`waiting_orders_count`, `avg_scan_speed_factor`), added Payment Method and Timestamp in Transaction Details modal, handles `UNASSIGNED_ORDER_ALERT`/`COUNTER_ASSIGNED`/`ORDER_FLAGGED`.
- [backend/tests/test_demo_payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_demo_payments.py) — updated deferred-order assertions for post-payment assignment, added `COUNTER_ASSIGNED` WS assertion, added `test_no_active_counters_keeps_paid_order_unassigned_for_admin` and `test_discrepancy_flag_persists_and_shows_in_analytics`.

### Earlier Uncommitted Files Preserved
`carts.py`, `ws.py`, `main.py`, `config.py`, `init_db.py`, `counters.py`, `router.py`, `models/__init__.py`, `models/order.py`, `models/payment.py`, `schemas/cart.py`, `schemas/order.py`, `schemas/payment.py`, `schemas/product.py`, `tests/conftest.py`, `tests/test_counter_assignment_authority.py`, `tests/test_priority_fixes.py`, `tests/test_admin_staff_separation.py`, `tests/test_counter_isolation.py`, `tests/test_full_lifecycle.py`, `tests/test_full_product_integration.py`, `tests/test_realtime_orchestration.py`, and `docs/archive/` renames.

---

## 4. Database Changes and Migration Details

- **New table `payments`** (`backend/app/models/payment.py`): `id`, `order_id` (FK `orders.id`, indexed), `customer_id` (FK `users.id`, indexed), `payment_reference` (unique, indexed), `payment_method`, `payment_mode` (`DEMO`), `amount`, `currency` (`INR`), `payment_status`, `idempotency_key` (unique, nullable, indexed), `created_at`, `updated_at`, plus partial unique index `uq_payments_order_simulated_success` on `(order_id) WHERE payment_status = 'SIMULATED_SUCCESS'`.
- **Additive `orders` columns** (`init_db.py` inside `begin_nested()` after inspecting existing columns): `payment_mode VARCHAR(16) DEFAULT 'DEMO'`, `payment_reference VARCHAR(64) DEFAULT NULL`.
- **Verified migration:** Ran `init_db()` against a synthetic legacy SQLite DB missing `payments` and the two columns → `MIGRATION_OK ('FS-LEGACY', 'PAID', 'DEMO', None)`. No existing records are deleted or reset.

---

## 5. Payment State Design

Separate lifecycles enforced server-side:
- **Payment status:** `PENDING` → `SIMULATED_SUCCESS` (or `SIMULATED_REFUNDED` on admin simulated refund). Legacy direct `POST /orders` keeps `"PAID"`/`"REFUNDED"` on `Order` while recording `SIMULATED_SUCCESS`/`SIMULATED_REFUNDED` on `Payment`.
- **Order verification status:** `PENDING` → `IN_PROGRESS` → `CLEARED` (or `FLAGGED` on escalated discrepancy, `CANCELLED` on refund).
- Payment confirmation **never** auto-clears an order.

---

## 6. Checkout Transaction & Idempotency Design

1. `POST /api/v1/orders` (`defer_payment: true`, `X-Idempotency-Key`): recalculates DB prices/5% GST/₹15 discount, atomically decrements stock (`UPDATE ... WHERE stock_qty >= qty RETURNING stock_qty`), marks cart `COMPLETED`, and creates `Order` with `payment_status="PENDING"`, `assigned_counter_number="UNASSIGNED"`.
2. `POST /api/v1/orders/{order_number}/pay` (`X-Idempotency-Key`): acquires `_payment_lock(db)` + `get_counter_lock(db)` (per-event-loop `asyncio.Lock` on SQLite; `SELECT ... FOR UPDATE` + `pg_advisory_xact_lock` on PostgreSQL), verifies ownership (`order.user_id == current_user.id`), checks idempotency (`409` on cross-user/cross-order reuse), rejects cancelled/refunded (`400`) and already-paid (`409`), recalculates total from `OrderItem` rows (`<= 0` → `400`), inserts `Payment`, updates `Order`, assigns active counter, and commits atomically (rollback on any failure).
3. Client double/triple clicks are locked by `state.isProcessingCheckout` + `btn.disabled = true` and protected server-side by unique idempotency keys and `uq_payments_order_simulated_success`.

---

## 7. Counter Assignment Behavior

- Strictly backend-controlled (`ALLOW_COUNTER_OVERRIDE = False`; production validator blocks override even via env var).
- Express counters (`03`, `07`) are preferred for `<= 5` units; large orders (`> 5` units) avoid express counters.
- Workload counts **only** `SETTLED_PAYMENT_STATUSES`, unverified, non-cancelled orders.
- Inactive counters are never assigned. If all counters are inactive at payment confirmation time, the paid order is preserved as `UNASSIGNED` and `UNASSIGNED_ORDER_ALERT` is sent to `admin`.

---

## 8. WebSocket Event Flow

All events publish **strictly after commit** on authenticated channels (`order:{n}`, `counter:{cn}`, `admin`; never `global` for order/payment data):
- Payment confirmation: `PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED`, `COUNTER_ASSIGNED` (or `UNASSIGNED_ORDER_ALERT` to `admin`), `NEW_ORDER_ASSIGNED`, `NEW_ORDER` (`counter:{cn}`), `NEW_TRANSACTION` (`admin` + `counter:{cn}`).
- Verification: `VERIFICATION_STARTED`, `VERIFICATION_PROGRESS`, `ORDER_FLAGGED`, `ORDER_CLEARED_RELEASED`, `TRANSACTION_UPDATED`.
- Cart: `CART_UPDATED` on authorized `/api/v1/ws/cart/{cart_id}`.
- Recovery: Customer, Staff, and Admin re-fetch authoritative REST state on WebSocket connect/reconnect; Customer also polls `/api/v1/orders/{n}` every 2s until cleared. Raw `?token=` values are scrubbed by `_TokenRedactionFilter` (`rawTokenLeakInServerLog: false`).

---

## 9. Portal Changes Summary

- **Customer (`frontend/index.html`):** Demo Payment modal (no fake provider names, server-validated summary, `Simulation only. No actual money will be transferred.`, processing lock), payment ref/mode/status/timestamp/verification display on Fast-Pass, receipt, and history, live `COUNTER_ASSIGNED` and `ORDER_FLAGGED` notices.
- **Staff (`frontend/staff.html`):** `Counter Demo Volume` label, `DEMO SIMULATED_SUCCESS · ₹...` pill, `payment_reference` in ledger/receipt, live discrepancy persistence via `POST /api/v1/staff/verify/discrepancy-action`, `ORDER_FLAGGED` handling.
- **Admin (`frontend/admin.html`):** `Demo Payment Volume` separated from `Real payments: ₹0.00`, `Pending • Failed • Refunded` counts, operations strip (`Customers`, `Active Carts`, `Checkouts`, `Being Verified`, `Flagged`, `Unassigned Paid`), fixed counter throughput/queue display, Payment Method & Timestamp in Transaction Details modal, simulated refund prompt, `UNASSIGNED_ORDER_ALERT` / `ORDER_FLAGGED` live toasts.

---

## 10. Automated Test Results

- **Inline JS syntax (`node --check`):**
  - `OK frontend/index.html 4 inline scripts`
  - `OK frontend/staff.html 5 inline scripts`
  - `OK frontend/admin.html 3 inline scripts`
- **Full backend suite (SQLite, isolated `/tmp` DB):**
  - Command: `DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_stage1_full.db ../.venv/bin/python -m pytest -q`
  - Result: **`139 passed, 20 warnings in 34.71s`** (0 failed, 0 skipped; warnings are pre-existing Starlette `HTTP_422_UNPROCESSABLE_ENTITY` and SQLAlchemy `noload` deprecation warnings).

---

## 11. Chrome Demonstration Results (`Chromium 161.0.8219.4`)

Script: `scanner-bench/stage1_chrome_demo.js` (isolated SQLite DB on port `8023`, fake camera video `fake_cam.y4m`).

- **Cart & persistence:** Scanned Maggi (`8901058003765`) + Classmate Notebook (`8902519009807`), added Parle-G (`8901719128608`) manually, increased Maggi to `2`, removed Parle-G, reloaded page → persisted `[[8901058003765, 2], [8902519009807, 2]]`, server total `₹176.10`.
- **Checkout & payment:** Double-click locked immediately (`⏳ Processing Demo Payment...`), sent `postOrders: 1`, `postPays: 1`; created `#FS-EA92B5`, Counter `03` (assigned post-payment), `DEMO-565D497796`, `DEMO`, `SIMULATED_SUCCESS`, `verification_status: PENDING`.
- **Staff verification & discrepancy:** Order appeared automatically at Counter `03`; unexpected scan `8901719128608` opened `#discrepancyCard`; escalating persisted `FLAGGED` and pushed live notice to customer (`verifText: "FLAGGED"`, `"Staff assistance required — please see the cashier at your counter."`); rescanning all 4 real items and clicking clear moved order to `CLEARED`.
- **Admin check:** `Demo Volume: ₹176.10`, ops strip (`Customers: 3 | Active Carts: 0 | Checkouts: 1 | Being Verified: 0 | Flagged: 0 | Unassigned Paid: 0`), Details modal confirmed `DEMO-565D497796`, `Payment Method: DEMO`, `Timestamp`, `CLEARED`; Counters tab displayed real throughput (`42.0`, `46.2`, `58.8`, `39.9`, `54.6 /min`).
- **Customer final check:** History showed `#FS-EA92B5`, `DEMO-565D497796`, `SIMULATED_SUCCESS`, and `Cleared`.
- **Responsive overflow (`scrollWidth - clientWidth`):**

| Viewport | Customer | Staff | Admin |
|---|---:|---:|---:|
| `1440×900` | `0px` | `0px` | `0px` |
| `1366×768` | `0px` | `0px` | `0px` |
| `768×1024` | `0px` | `0px` | `0px` |
| `390×844` | `0px` | `0px` | `0px` |
| `360×800` | `0px` | `0px` | `0px` |

- **Errors & security:** `consoleErrors: []`, `pageErrors: []`, `failedRequests: []`, `rawTokenLeakInServerLog: false`.

### Screenshots ([docs/qa/stage1-checkout/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/))
- [01_checkout_demo_modal.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/01_checkout_demo_modal.png)
- [02_customer_payment_confirmed.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/02_customer_payment_confirmed.png)
- [03_staff_discrepancy.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/03_staff_discrepancy.png)
- [04_staff_cleared.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/04_staff_cleared.png)
- [05_admin_overview.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/05_admin_overview.png)
- [06_admin_tx_details.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/06_admin_tx_details.png)
- [07_customer_history_final.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/07_customer_history_final.png)
- [results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage1-checkout/results.json)

---

## 12. Remaining Bugs, Limitations & Required Future Tests

- **Minor polish / known audit items (untouched):**
  - `staff.html` cleared card still shows static label `CONFIRMED ₹PAID` instead of `SIMULATED_SUCCESS` / `DEMO`.
  - Earlier audit items `BUG-006` (empty `#scannerFeedbackText` on unknown barcode), `BUG-008` (checkout accepts nonexistent `cart_id`), and `BUG-009` (dedicated `/admin/customers`, `/admin/sessions`, `/staff/carts` directory pages) remain for Stage 2.
  - Abandoned `PENDING` deferred orders hold decremented stock until cancelled/expired (no background TTL reaper yet).
  - Admin has no one-click UI button yet to manually reassign an `UNASSIGNED` paid order after reopening a counter.
- **PostgreSQL-specific tests still required:** No PostgreSQL/Docker in this workspace. Before production, run concurrent `POST /orders`, concurrent `POST /orders/{n}/pay`, concurrent `POST /carts/{id}/items`, `pg_advisory_xact_lock`, `SELECT ... FOR UPDATE`, `uq_payments_order_simulated_success`, and `init_db()` migrations against a real PostgreSQL instance (Render/Neon).
- **Physical device tests still required:** Real iPhone Safari, iOS installed PWA, Android Chrome, Samsung Internet, and Android PWA camera/autofocus/background-resume tests (desktop Chromium emulation does not verify hardware cameras).
- **Recommended next development stage:** Stage 2 — Customer directory/profiles, persistent shopping sessions/abandoned-order expiry, manual reassign action for `UNASSIGNED` orders, and real PostgreSQL verification — after owner review and explicit approval to commit/push.

---

## 13. Acceptance Checklist

- [x] Customer can scan products.
- [x] Cart persists.
- [x] Checkout validates the cart.
- [x] Demo payment succeeds through the backend.
- [x] Payment is recorded exactly once.
- [x] Order is created exactly once.
- [x] Backend assigns the counter (post-payment; `UNASSIGNED` if no active counter).
- [x] Staff receives the correct order.
- [x] Staff can verify the products.
- [x] Discrepancies are handled correctly (`FLAGGED` persisted + pushed to customer/admin).
- [x] Staff can clear the order.
- [x] Admin sees the transaction and order.
- [x] Customer sees the final cleared status.
- [x] All three portals show consistent information.
- [x] Existing regression tests pass (`139 passed, 0 failed`).
- [x] Chrome responsive checks pass (`0px` overflow at all 5 viewports).
