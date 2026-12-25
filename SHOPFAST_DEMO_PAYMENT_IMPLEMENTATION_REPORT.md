# SHOPFAST — Demo Payment Implementation Report

- **Branch:** `feat/counter-authority-sync` (base commit `a4dd90a`; all Stage 1 and `BUG-001`–`BUG-004` uncommitted work preserved)
- **Scope:** Simulated **Demo Payment** flow across Customer, Staff, Admin, Backend, SQLite/PostgreSQL schema, and WebSockets. No real payment gateway, external SDK, card/UPI/bank collection, or real fund transfer was added.
- **Git / Deploy status:** Nothing committed, pushed, merged, or deployed. No unrelated Stage 2 work started.

---

## 1. Existing Payment Architecture Discovered

- `POST /api/v1/orders` in [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) previously created orders directly with hardcoded `payment_status="PAID"` and no separate `payments` table, `payment_reference`, or `payment_mode`.
- `frontend/index.html` `#paymentModalOverlay` listed placeholder provider names (`GPay / PhonePe / Paytm`, `Visa / Mastercard / RuPay`, `HDFC / SBI / ICICI / Axis`).
- `frontend/staff.html` and `frontend/admin.html` labeled simulated totals as `Counter Revenue Today`, `Store Revenue`, and `Total Store Revenue Today`.
- Refunds in [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) flipped `order.payment_status = "REFUNDED"` and `verification_status = "CANCELLED"` without a payment record or simulated-refund state.
- Existing backend tests (`130` tests including `test_payment_trust.py`, `test_full_lifecycle.py`, `test_counter_isolation.py`, and `test_priority_fixes.py`) asserted that legacy direct `POST /api/v1/orders` calls return `payment_status == "PAID"` and legacy refunds return `"REFUNDED"`.

---

## 2. Implementation Approach

A minimal, additive, two-step **Demo Payment** workflow was built on the existing checkout endpoint without duplicating the order pipeline or breaking legacy tests:

1. **Customer Checkout (`defer_payment: true`, `payment_method: "DEMO"`):**
   - `POST /api/v1/orders` validates items/prices/stock, atomically decrements stock, assigns the counter via `_assign_counter()`, closes the cart, and persists the order with `payment_status="PENDING"`, `payment_mode="DEMO"`, `payment_reference=None`, `verification_status="PENDING"`.
   - Unpaid orders do **not** enter staff/admin active queues and cannot be verified or refunded by staff/admin.
2. **Demo Payment Confirmation (`POST /api/v1/orders/{order_number}/pay`):**
   - Authenticated order owner explicitly confirms Demo Payment.
   - Server recalculates total from persisted `OrderItem` rows, ignores client-supplied `amount`/`payment_status`/`payment_reference`, creates a `Payment` row (`payment_mode="DEMO"`, `payment_status="SIMULATED_SUCCESS"`, `payment_reference="DEMO-<10HEX>"`), and updates the order atomically (`order.payment_status="SIMULATED_SUCCESS"`, `order.verification_status` remains `"PENDING"`).
   - Publishes WebSocket events strictly **after** commit.
3. **Legacy API compatibility (`defer_payment: false`, default):**
   - Existing direct `POST /api/v1/orders` callers keep `order.payment_status="PAID"` while atomically inserting a traceable `Payment(payment_mode="DEMO", payment_status="SIMULATED_SUCCESS")` row. Legacy `"PAID"` orders still refund to `"REFUNDED"` (and their `Payment` row updates to `"SIMULATED_REFUNDED"`).

---

## 3. Backend Files Modified / Added

- **Added:**
  - [backend/app/models/payment.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/payment.py) — `Payment` model, status constants (`SETTLED_PAYMENT_STATUSES`, `REFUNDED_PAYMENT_STATUSES`), and partial unique index `uq_payments_order_simulated_success`.
  - [backend/app/schemas/payment.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/payment.py) — `DemoPaymentRequest`, `PaymentRead`, `DemoPaymentResponse`.
  - [backend/app/api/v1/endpoints/payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) — `POST /api/v1/orders/{order_number}/pay` and `GET /api/v1/orders/{order_number}/payment`.
  - [backend/app/services/payment_events.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/payment_events.py) — shared post-commit broadcaster for `PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED`, `NEW_ORDER_ASSIGNED`, `NEW_ORDER`, and `NEW_TRANSACTION`.
  - [backend/tests/test_demo_payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_demo_payments.py) — 7 focused regression tests.
- **Modified:**
  - [backend/app/models/\_\_init\_\_.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/__init__.py), [backend/app/models/order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/order.py) — exported `Payment`; added `payment_mode`, `payment_reference`, and `payments` relationship on `Order`.
  - [backend/app/db/init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py) — registers `Payment` for `create_all`; additive `orders.payment_mode` and `orders.payment_reference` column migrations inside `begin_nested()`.
  - [backend/app/schemas/order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/order.py), [backend/app/schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py) — added `"DEMO"` method, `defer_payment`, `payment_mode`, `payment_reference`, and analytics breakdown fields (`demo_payment_volume`, `real_payment_volume`, `pending_payments_count`, `failed_payments_count`, `refunded_payments_count`, `refunded_payments_volume`).
  - [backend/app/api/v1/router.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/router.py) — registered `payments.router`.
  - [backend/app/api/v1/endpoints/orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) — added `defer_payment`, created traceable `Payment` row on immediate orders, reused `broadcast_paid_order_events`, updated queue-load and QR checks to use shared payment status constants.
  - [backend/app/api/v1/endpoints/staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py), [backend/app/api/v1/endpoints/counters.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/counters.py) — active queues/metrics require `SETTLED_PAYMENT_STATUSES` (unpaid `PENDING` orders excluded).
  - [backend/app/api/v1/endpoints/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), [backend/app/services/admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) — blocked staff verification on unpaid orders; blocked refunding unpaid orders (`400`); updated simulated refunds (`SIMULATED_REFUNDED` on `Payment` and demo orders, `"REFUNDED"` preserved on legacy `"PAID"` orders) with `ORDER_PAYMENT_UPDATED` broadcast; exposed `payment_mode`, `payment_reference`, and separated Demo vs Real analytics.
  - [backend/tests/test_counter_assignment_authority.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_counter_assignment_authority.py) — added `delete(Payment)` before `delete(Order)` so SQLite test resets (foreign keys off by default) do not leave orphaned `payments.order_id` rows.

---

## 4. Frontend Files Modified

- [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html):
  - Replaced placeholder provider options in `#paymentModalOverlay` with a single **Demo Payment** card (`Simulation only. No actual money will be transferred.`), item/subtotal/discount/tax/total summary, inline error banner (`#paymentModalError`), and `Pay Now (Demo)` CTA.
  - Updated `processCustomerCheckout()` to disable immediately (`⏳ Processing Demo Payment...`), prevent repeated clicks, create/reuse a pending order (`defer_payment: true`), confirm via `POST /api/v1/orders/{order_number}/pay`, and transition to `#screen-success` only after server confirmation of `SIMULATED_SUCCESS`.
  - Added `payment_reference`, `payment_mode` (`DEMO`), `payment_status`, timestamp, and `verification_status` (`PENDING`) to `#screen-success`, `restoreCompletedOrderFromStorage()`, `#receiptModalOverlay`, `loadHistory()`, and `openOrderDetail()`.
  - Handled `PAYMENT_SUCCEEDED` / `ORDER_PAYMENT_UPDATED` in `connectOrderWebSocket()`.
- [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html):
  - Renamed KPI to `Counter Demo Volume` (`Simulated payments (DEMO)`).
  - Updated active header pill (`DEMO SIMULATED_SUCCESS · ₹...`), recent checkouts, transactions ledger, and receipt modal to display `payment_mode`, `payment_status`, and `payment_reference`.
  - Handled `PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED` in `handleWsMessage()`.
  - Added `.paid`, `.simulated_success`, `.simulated_refunded`, and `.failed` badge styles matching existing colors.
- [frontend/admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html):
  - Renamed header pill (`Demo Volume: ₹...`), KPI 1 (`Demo Payment Volume`, sub `Simulated only — Real payments: ₹0.00`), KPI 2 sub (`Pending • Failed • Refunded`), and counter table header (`Demo Volume`).
  - Displayed `payment_mode`, `payment_status`, and `payment_reference` in Overview stream, Transactions ledger, and Details modal; enabled Refund button on `SIMULATED_SUCCESS` orders with simulated-refund confirmation prompt.
  - Handled `PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED` in `handleAdminWsMessage()`.

---

## 5. Database Model, Migration & Rollback

- **New table `payments`:** `id` (PK), `order_id` (FK `orders.id` `ON DELETE CASCADE`, indexed), `customer_id` (FK `users.id` `ON DELETE SET NULL`, indexed), `payment_reference` (unique, indexed), `payment_method`, `payment_mode` (`DEMO`), `amount`, `currency` (`INR`), `payment_status`, `idempotency_key` (unique, nullable, indexed), `created_at`, `updated_at`, plus partial unique index `uq_payments_order_simulated_success` on `(order_id) WHERE payment_status = 'SIMULATED_SUCCESS'` (compatible with both SQLite and PostgreSQL).
- **Additive columns on `orders`:** `payment_mode VARCHAR(16) DEFAULT 'DEMO'`, `payment_reference VARCHAR(64) DEFAULT NULL`.
- **Migration safety:** Verified on a synthetic legacy SQLite database lacking `payments`, `orders.payment_mode`, and `orders.payment_reference`:
  - Output: `MIGRATION_OK ('FS-LEGACY', 'PAID', 'DEMO', None) ['id', 'order_id', 'customer_id', 'payment_reference', 'payment_method', 'payment_mode', 'amount', 'currency', 'payment_status', 'idempotency_key', 'created_at', 'updated_at']`.
  - No existing orders, carts, users, or products are deleted or overwritten.
- **Rollback considerations:** Additive only; reverting code leaves existing orders intact and readable, and `payments` can be dropped separately without touching `orders` if ever needed.

---

## 6. Payment Status & Order Verification Lifecycle

Payment status and order verification status remain strictly separate:

| Stage | `payment_status` (Order / Payment) | `verification_status` (Order) |
|---|---|---|
| Deferred order created (`defer_payment: true`) | `PENDING` / (none) | `PENDING` |
| Customer clicks Pay Now (Demo) | `SIMULATED_SUCCESS` / `SIMULATED_SUCCESS` | `PENDING` (never auto-cleared) |
| Staff looks up & begins scan | `SIMULATED_SUCCESS` / `SIMULATED_SUCCESS` | `IN_PROGRESS` |
| Staff completes verification | `SIMULATED_SUCCESS` / `SIMULATED_SUCCESS` | `CLEARED` |
| Admin issues simulated refund | `SIMULATED_REFUNDED` / `SIMULATED_REFUNDED` | `CANCELLED` |
| Legacy direct `POST /orders` (`defer_payment: false`) | `PAID` / `SIMULATED_SUCCESS` (ref: `DEMO-...`) | `PENDING` → `IN_PROGRESS` → `CLEARED` (refund: `REFUNDED` / `SIMULATED_REFUNDED`) |

---

## 7. Security Controls

- No card numbers, UPI PINs, bank credentials, or fake provider logos collected or displayed.
- `POST /api/v1/orders/{order_number}/pay` requires authentication and enforces `order.user_id == current_user.id` (blocks other customers and counter staff with `403`).
- `GET /api/v1/orders/{order_number}/payment` restricts reads to order owner, assigned counter staff, or `store_admin`.
- Client-supplied `amount`, `payment_status`, and `payment_reference` are ignored; server recalculates payable amount from persisted `OrderItem` rows and rejects `<= 0` totals.
- Idempotency key + per-event-loop SQLite lock + PostgreSQL `SELECT ... FOR UPDATE` + DB partial unique index prevent duplicate successful payments under retries or concurrency.
- Payment creation and order update happen inside one atomic transaction with rollback on `HTTPException`, `IntegrityError`, or `SQLAlchemyError`.
- WebSocket events (`PAYMENT_CREATED`, `PAYMENT_SUCCEEDED`, `ORDER_PAYMENT_UPDATED`, `NEW_ORDER_ASSIGNED`, `NEW_TRANSACTION`) are emitted strictly **after commit** and scoped only to `order:{n}`, `counter:{cn}`, and `admin` (never `global`).
- Uvicorn `_TokenRedactionFilter` from `BUG-002` prevented any raw `?token=` leaks during testing (`rawTokenLeakInServerLog: false`).

---

## 8. Automated Tests & Exact Results

- **Inline JS syntax checks (`node --check`):**
  - `OK frontend/index.html 4 inline scripts`
  - `OK frontend/staff.html 5 inline scripts`
  - `OK frontend/admin.html 3 inline scripts`
- **Focused suite (`tests/test_demo_payments.py`):**
  - `7 passed, 8 warnings in 2.80s`
  - Covers: happy path + unpaid queue/verification block + separate status lifecycle, auth/ownership/forged fields/cancelled/zero-total/already-paid/unpaid-refund negative tests, idempotency replay + cross-user key `409` + 6 concurrent payments (`[200, 409, 409, 409, 409, 409]`), DB failure rollback (`503`, zero payment rows, order stays `PENDING`), simulated refund + no double stock restore + analytics delta, WebSocket delivery/auth isolation + REST recovery after reconnect, legacy direct `POST /orders` traceability + idempotent `init_db()`.
- **Full backend test suite (SQLite):**
  - Command: `DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_demo_pay_full3.db ../.venv/bin/python -m pytest -q`
  - Result: **`137 passed, 20 warnings in 32.13s`** (0 failed, 0 skipped; 130 prior tests including `BUG-001`–`BUG-004` and Stage 1 counter authority + 7 new demo payment tests).

---

## 9. Chrome End-to-End Demonstration (`Chromium 161.0.8219.4`)

Executed via `scanner-bench/demo_payment_chrome_e2e.js` (isolated SQLite DB on port `8022`, fake camera video `fake_cam.y4m`):

- **Modal check:** `hasDemoPaymentLabel: true`, `hasSimulationDisclaimer: true`, `noFakeProviders: true`, `summaryTotal: "₹80.55"`, `payBtnVisibleInViewport: true` (`390×844`).
- **Double/triple-click protection:** `disabledImmediately: true`, `textImmediately: "⏳ Processing Demo Payment..."`, `postOrders: 1`, `postPays: 1`.
- **Customer confirmation & reload:** Order `#FS-FABD8E` (run 1) / `#FS-749BCD` (run 2), Counter `03`, Payment Ref `DEMO-CD9709B185`, `DEMO`, `SIMULATED_SUCCESS`, `verification_status: PENDING`; persisted cleanly after full page reload; `overflowPx: 0`.
- **Staff verification:** Header pill `DEMO SIMULATED_SUCCESS · ₹80.55` (`overflowPx: 0`); after item scan & complete, `payment_status` stayed `SIMULATED_SUCCESS` while `verification_status` became `CLEARED`; Staff ledger displayed `SIMULATED_SUCCESS`, `DEMO · DEMO-CD9709B185`, and `CLEARED`.
- **Admin dashboard & ledger:** Header `Demo Volume: ₹80.55`, KPI `₹80.55`, breakdown `Simulated only — Real payments: ₹0.00`, counts `Pending: 0 • Failed: 0 • Refunded: 0`, `overflowPx: 0`; Transactions table showed `#FS-749BCD`, `DEMO-CD9709B185`, `DEMO`, `SIMULATED_SUCCESS`, `CLEARED`.
- **Customer history:** Showed `#FS-749BCD`, `DEMO-CD9709B185`, `SIMULATED_SUCCESS`, and `Cleared`.
- **Errors & logs:** `consoleErrors: []`, `pageErrors: []`, `failedRequests: []`, `rawTokenLeakInServerLog: false`.

### Screenshots ([docs/qa/demo-payment/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/))
- [01_demo_payment_modal.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/01_demo_payment_modal.png)
- [02_customer_payment_success.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/02_customer_payment_success.png)
- [03_staff_counter_verification.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/03_staff_counter_verification.png)
- [04_staff_transactions.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/04_staff_transactions.png)
- [05_admin_overview_demo_volume.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/05_admin_overview_demo_volume.png)
- [06_admin_transactions.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/06_admin_transactions.png)
- [07_customer_history_cleared.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/07_customer_history_cleared.png)
- [results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/demo-payment/results.json)

---

## 10. Remaining Limitations & Required Confirmations

- **Limitations:**
  - PostgreSQL (`SELECT ... FOR UPDATE`, partial unique index, concurrent `/pay`) was **not live-tested** in this workspace (no PostgreSQL or Docker available).
  - If a customer completes Step 1 (`POST /orders`, which decrements stock) and closes the browser before Step 2 (`POST /pay`), the `PENDING` order remains unpaid and holds stock until cancelled/paid — automatic expiry/stock-release for abandoned pending orders is out of scope here (belongs in Stage 3 lifecycle work).
  - Real-device iPhone/Android testing was not executed for this task.
  - `pendingPaymentOrder` is kept in memory only (not `sessionStorage`) during a session retry before payment succeeds.
  - No `FAILED` payment simulation trigger is exposed to customers (only `SIMULATED_SUCCESS` on valid orders).
- **Confirmations:**
  - **No real payment gateway was integrated.**
  - **No real financial transaction occurred.**
  - **Existing UI/UX was preserved** (same layout, palette, typography, components, and scanner screen; only minimal demo-payment summary/metadata additions and honest `Demo Volume` labeling).
  - **Existing priority fixes (`BUG-001`–`BUG-004`) and Stage 1 counter-assignment authority remain functional** (`137 passed, 0 failed`).
