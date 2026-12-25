# SHOPFAST — Stage 7 Report: Real-Device Readiness, Scanner QA & Store-Environment Testing

> **Date:** 2026-12-25  
> **Branch:** `feat/counter-authority-sync` (base `a4dd90a`, tracking `origin-ssh/main`)  
> **Prerequisite Report:** [SHOPFAST_STAGE_6_INVENTORY_RELIABILITY_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_6_INVENTORY_RELIABILITY_REPORT.md)  
> **Companion Documents:**  
> - [docs/qa/stage7/defect_register.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/defect_register.md)  
> - [docs/qa/stage7/browser_test_results.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/browser_test_results.md)  
> - [docs/qa/stage7/device_test_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/device_test_checklist.md)  
> **Git actions taken:** None. **No commit, push, merge, deploy, reset, data deletion, or Stage 8 work performed.**

---

## Final Gate Decision

**`CONDITIONAL PASS`**

- **Why it is not `FAIL`:** All **166 backend pytest tests** passed (with 0 failures), all **12 inline `<script>` blocks** passed syntax checks, and the full headless Chromium multi-viewport + multi-terminal QA suite passed with **0 uncaught page errors**, **0px horizontal overflow** across 6 viewports, **100% pass on verified Stage 7 race fixes** (including a newly caught **P0** `/pay` vs reservation-expiry race in [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py)), and **zero secret/token leakage**.
- **Why it is `CONDITIONAL PASS` (not `PASS`):**
  1. **PostgreSQL** (`psql`/`postgres`/`docker`) is not installed in this environment (**`NOT TESTED`** locally).
  2. **Physical iPhone Safari, physical Android Chrome/Samsung Internet, and physical USB/Bluetooth barcode-wand hardware** cannot be executed from a Linux container (**`NOT TESTED`**; camera checks in this report are **`SIMULATED`** only).
  3. **`html5-qrcode@2.3.8`** in the offline sandbox was routed from local `scanner-bench/html5-qrcode-2.3.8.min.js` (`net::ERR_INTERNET_DISCONNECTED` for CDN resources in sandbox).

---

## 1. Git State & Files Inspected / Changed

- **Git branch & commit:** `feat/counter-authority-sync` at base `a4dd90a`.
- **Stage 1–6 files independently audited:** [init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py), [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py), [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py), [products.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/products.py), [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), [staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py), [orchestration_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/orchestration_service.py), [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py), [inventory_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/inventory_service.py), [index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html), [staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html), [admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html).

**Files Changed in Stage 7:**
- [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) — **P0 fix:** atomic conditional `UPDATE` on `Order` (`WHERE id=? AND payment_status='PENDING' AND verification_status!='CANCELLED' AND stock_released_at IS NULL RETURNING id`) + `await db.refresh(order)` so `POST /orders/{n}/pay` and `expire_stale_reservations()` can never both win on the same order.
- [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) — **P1 fix:** deterministic `sorted(payload.items, key=lambda x: x.product_barcode)` iteration inside `create_order()` so multi-item PostgreSQL row updates lock `products` in consistent order without deadlocks.
- [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) — **P1 fix:** serialized `adjust_product_stock()`, `reconcile_product_stock()`, `update_admin_product()`, and `import_products_csv()` with `get_counter_lock(db)` on SQLite and ordered `.with_for_update()` on PostgreSQL.
- [staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html) — **P2 + P3 fix:** added `stopStaffCamera()` cleanup on tab switch, logout, `visibilitychange` (hidden), and `pagehide`; double-tap `cameraStarting` guard; `playsinline` + `webkit-playsinline` + `muted` on `<video>`; distinct camera-denied guidance; vertical `#toastContainer` stack (cap 4) + `escHtml(msg)` escaping.
- [admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) — **P2 + P3 fix (`AUD-007`):** vertical `#toastContainer` stack (cap 4) + `escHtml(msg)` (`BUG-011`); `white-space: nowrap` on `.status-badge`; wider `min-width:210px` search input (`"Search name or barcode..."`); `overflow-x: auto` on `.data-table-card` + compact `Stock` button label so all 9 catalog columns fit cleanly without clipping `Deactivate`; `1 item` / `N items` grammar fix.
- [index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) — **P3 fix (`AUD-007` / `BUG-013`):** `<span id="scannerBarItemLabel">Items</span>` dynamically updates to singular `Item` when cart count is `1`.
- [test_stage7_reliability_and_races.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage7_reliability_and_races.py) — 4 new Stage 7 concurrency, PostgreSQL DDL check, and `AUD-007` regression tests.
- Reports & QA deliverables: this report + [defect_register.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/defect_register.md), [browser_test_results.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/browser_test_results.md), [device_test_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/device_test_checklist.md).

---

## 2. Stage 6 Independent Audit Findings

Inspecting the actual code (not trusting prior reports) confirmed:
- **Valid as built:** Physical/Reserved/Available math (`Product.stock_qty` = available, `reserved` = active unpaid `PENDING` non-cancelled orders with `stock_released_at IS NULL`), `AUD-006` active queue query matching `get_counter_workload()`, `SALE_FINALIZED` zero-delta audit (no double deduction), idempotent refund + atomic `stock_released_at` guard, formula-safe CSV export (`'` prefix, zero credentials), strict atomic CSV import with `confirm_updates=true`, historical `order_items.unit_price` snapshot preservation, and `require_store_admin` RBAC across all inventory endpoints.
- **Defects discovered and fixed:**
  1. **`S7-PAY-001` (P0 — FIXED):** `confirm_demo_payment()` in `payments.py` assigned ORM fields instead of executing an atomic conditional `UPDATE`. Under an actual `asyncio.gather` race against `expire_stale_reservations()`, **both** returned success on `FS-BF1AF8` (order cancelled + stock released **and** customer charged + counter assigned). Fixed via atomic `UPDATE ... WHERE payment_status='PENDING' AND verification_status!='CANCELLED' AND stock_released_at IS NULL RETURNING id`.
  2. **`S7-INV-001` (P1 — FIXED):** `adjust_product_stock()`, `reconcile_product_stock()`, `update_admin_product()`, and `import_products_csv()` lacked `get_counter_lock(db)` on SQLite (and deterministic barcode locking in `import_products_csv` / `create_order` on PostgreSQL).
  3. **`S7-CAM-001` (P2 — FIXED):** `staff.html` `toggleStaffCamera()` did not stop the camera on tab switch, logout, `visibilitychange`, or `pagehide`, lacked `playsinline`/`muted` attributes, and lacked `cameraStarting` concurrency guard.
  4. **`AUD-007` (P2/P3 — PARTIALLY FIXED / DOCUMENTED):** Fixed `BUG-011` overlapping horizontal toasts + toast HTML escaping, `OUT OF STOCK` badge 2-line wrap, `Deactivate` button right-edge clipping found in visual inspection, catalog search truncation, and `BUG-013` `"1 Items"` grammar. Documented **`BUG-014`** (`UPC-E` JS decoder limitation in `html5-qrcode@2.3.8`) and **`BUG-015`** (**10 / 23** seed barcodes fail GS1 check-digit validation — left stable so existing test/DB references are preserved). See full details in [defect_register.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/defect_register.md).

---

## 3. Summary of Automated Test Totals

- **Python syntax (`py_compile`):** Passed on all modified Python files.
- **Inline JavaScript syntax (`vm.Script`):** **12 / 12** `<script>` blocks OK (`index.html`: 4, `staff.html`: 5, `admin.html`: 3).
- **Full backend pytest suite** (`DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_s7_full2.db ../.venv/bin/python -m pytest -q`):
  - **`166 passed, 24 warnings in 116.49s (0:01:56)`** (0 failed, 0 skipped; up from `162` in Stage 6).
  - Pre-existing warnings: `starlette.testclient` `httpx`, `SADeprecationWarning: noload`, `HTTP_422_UNPROCESSABLE_ENTITY`.

---

## 4. Customer, Staff, Scanner & Multi-Terminal QA Summary

Full run details and screenshot evidence live in [browser_test_results.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/browser_test_results.md) (headless Chromium `161.0.8219.4`, isolated `/tmp/shopfast_s7_qa.db`, port `8029`):
- **Customer mobile-browser acceptance:** **`PASS`** across `360×800`, `375×812`, `390×844`, `430×932`, and `768×1024` (`0px` horizontal overflow, `44px` bottom nav targets, `44px` manual input, cart refresh recovery, multi-tab sync, demo checkout, backend counter authority enforced, order history, logout token revocation `401`, no token in DOM/logs).
- **Barcode scanner & camera:** **`SIMULATED`** (`fake_cam.y4m` auto-decoded `8901058003765`, `playsinline`/`muted` set, camera stops on leave `0` videos, reopens with `1` video, permission-denied `NotAllowedError` shows iPhone Settings / address bar retry prompt; unknown/invalid barcode error cards & 12-digit fallback `PASS` via manual input).
- **Staff mobile (`390×844`) & verification:** **`PASS`** (wrong-counter staff blocked `403`, queue load, concurrent accept idempotent, discrepancy escalate → resolve → scan → complete, duplicate completion blocked `409`, camera `playsinline`/`muted` & clean stop on tab switch, logout token revocation `401`; harmless `401` on in-flight background poll right as `staffLogout()` clears token noted in defect register).
- **Multi-terminal races:** **`PASS`** (5 shoppers competing for stock `2` → `2` winners, `3` rejected `400`, never negative; client `preferred_counter: "04"` ignored cleanly by backend; Admin `AUD-007` vertical toast stack `4` toasts / `0` overlaps / XSS escaped, single-line badge, `Deactivate` visible inside card).

---

## 5. Browser / Device Compatibility Matrix

| Target / Environment | Verification Status | Notes / Evidence |
|---|---|---|
| Headless Chromium `161.0.8219.4` Desktop (`1440×900`, `1366×768`) | **PASS** | Automated UI + API flows in [browser_test_results.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/browser_test_results.md) |
| Headless Chromium Mobile Viewports (`360×800`, `375×812`, `390×844`, `430×932`, `768×1024`) | **PASS** | `0px` horizontal overflow, `44px` bottom nav targets |
| Chromium Camera Decoding (`fake_cam.y4m`, local `html5-qrcode`) | **SIMULATED** | Not real lens/lighting/autofocus; offline sandbox routed JS locally |
| Chromium Camera Denied (`NotAllowedError` init-script stub) | **SIMULATED** | Verified permission guidance text & Retry UI |
| Physical iPhone Safari & Installed PWA | **NOT TESTED** | Execute [device_test_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/device_test_checklist.md) |
| Physical Android Chrome & Samsung Internet & Android PWA | **NOT TESTED** | Execute [device_test_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/device_test_checklist.md) |
| Physical USB / Bluetooth Barcode Wand | **NOT TESTED** | Staff keydown buffer tested by code inspection/JS events only (`150ms` timeout) |
| Multi-Worker PostgreSQL Database | **NOT TESTED** | `psql`/`postgres`/`docker` unavailable in environment |

---

## 6. PostgreSQL Readiness & Exact Staging Commands

DDL & SQL audit (`init_db.py`, `orders.py`, `payments.py`, `admin.py`, `orchestration_service.py`):
- Zero `DATETIME` literals remain (`TIMESTAMP` on PG, `TEXT` on SQLite); all `ALTER TABLE` statements check existing columns first and execute inside `begin_nested()` savepoints; `uq_users_active_registered_email_lower` and `uq_inventory_audit_idempotency_key` use PG-valid partial unique syntax; multi-item checkout and CSV updates lock products in sorted `barcode` order with `.with_for_update()` on PG.
- **Exact staging PostgreSQL verification commands (run before production cutover):**

```bash
export DATABASE_URL="postgresql+asyncpg://<USER>:<PASSWORD>@<HOST>:5432/<STAGING_DB>?sslmode=require"
export ENVIRONMENT="production"
export INITIAL_ADMIN_USERNAME="storeadmin"
export INITIAL_ADMIN_PIN="<STRONG_PIN>"

# 1. Initialize clean schema + inspect tables/indexes (should exit 0 cleanly twice in a row)
cd backend
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"
../.venv/bin/python -c "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"

# 2. Run full backend test suite against disposable staging Postgres
# (Use a dedicated test DB; never run pytest against production data)
ENVIRONMENT=development ../.venv/bin/python -m pytest -q

# 3. Boot multi-worker server for concurrent checkout / refund / reconcile stress test
cd ..
.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000 --workers 4
```

Staging PostgreSQL checks to confirm:
- Duplicate active registered email rejected (`409`) via `uq_users_active_registered_email_lower` while multiple guest `NULL` emails succeed.
- Concurrent reservation creation never yields negative `products.stock_qty`.
- Concurrent refunds execute `REFUND_RESTORED` exactly once.
- Concurrent reconciliation during active reservation returns `409`.
- `uq_inventory_audit_idempotency_key` deduplicates retried stock adjustments across 4 workers.

---

## 7. Remaining Risks & Next Steps Requiring Approval

1. **Unverified PostgreSQL & multi-worker contention** (must execute staging checklist above).
2. **Unverified physical camera optics/lighting/Safari WebKit/Samsung Internet/PWA/USB barcode wand** (owner to execute [device_test_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/device_test_checklist.md)).
3. **Offline cold-start CDN dependency:** `html5-qrcode@2.3.8` still loads from external CDN (`unpkg`/`jsdelivr`) rather than a bundled `/static/` file — if store Wi-Fi has no internet, browser camera scanning won't initialize unless cached (manual barcode entry still works).
4. **No Git commit/push/deploy performed:** Review all diffs on `feat/counter-authority-sync` before approving commit/merge to `main`.
