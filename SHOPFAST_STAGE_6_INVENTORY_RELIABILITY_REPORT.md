# SHOPFAST — Stage 6 Report: Inventory Reliability, Stock Ledger, Reservation Safety & Admin Queue Correction

> **Date:** 2026-12-24  
> **Branch:** `feat/counter-authority-sync` (base `a4dd90a`, tracking `origin-ssh/main`)  
> **Prerequisite Report:** [SHOPFAST_STAGE_5_ADMIN_MANAGEMENT_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_5_ADMIN_MANAGEMENT_REPORT.md)  
> **Git actions taken:** None. **No commit, push, merge, deploy, reset, data deletion, or Stage 7 work performed.**

---

## Status Summary

| Category | Items |
|---|---|
| **Implemented and verified** (SQLite + pytest + headless Chromium `161.0.8219.4`) | **`AUD-006` fixed** (`active_queue_length` reads settled, unverified, non-cancelled/non-cleared `orders` instead of legacy `queue_tickets`); append-only stock movement ledger on `inventory_audit_logs` (`INITIAL_STOCK`, `MANUAL_INCREASE`, `MANUAL_DECREASE`, `RESERVATION_CREATED`, `RESERVATION_EXPIRED`, `SALE_DEDUCTED`, `SALE_FINALIZED`, `REFUND_RESTORED`, `RECONCILIATION`, `CSV_IMPORT`) with `order_number` + `idempotency_key` deduplication; append-only `product_price_history` preserving historical `order_items.unit_price`; Physical / Reserved / Available stock view (`GET /api/v1/admin/products/inventory-summary`) + configurable `LOW_STOCK_THRESHOLD=10`; atomic reservation expiry & refund release (`WHERE stock_released_at IS NULL RETURNING id`); safe shelf reconciliation (`POST /api/v1/admin/products/{barcode}/reconcile`, `409` on active unpaid reservations or stale `expected_current_stock`); formula-safe CSV export (`GET /api/v1/admin/products/export-csv`) and atomic row-validated CSV import (`POST /api/v1/admin/products/import-csv`, `confirm_updates=true` required before overwriting existing barcodes, accepts `stock_qty` or `available_stock`); `frontend/admin.html` `tab-catalog` upgraded (preserving ShopFast theme) with Physical/Reserved/Available columns, `Reserved Only` filter, `Movement Type` filter, `Reconcile`/`History`/`Import CSV` modals, and `Export CSV` download; legacy SQLite migration verified; `162 passed, 24 warnings` pytest suite; Chrome acceptance demo `14/14` positive checks `true`, `rawTokenLeakedInServerLog: false`, `0` uncaught page errors, `0px` overflow across 5 viewports. |
| **Implemented but not fully verified** | PostgreSQL `SELECT ... FOR UPDATE` and partial unique index `uq_inventory_audit_idempotency_key` under multi-worker load; live multi-terminal WS push latency on real store Wi-Fi. |
| **Not implemented** | Multi-store `Store` architecture (out of scope); supplier purchase orders / FIFO batch costing / automated reorder jobs; real payment gateway (prohibited — `DEMO` only). |
| **Blocked by environment** | Live **PostgreSQL** migration & concurrency testing (`psql`/`postgres`/`docker` not installed locally); physical **iPhone Safari / Android Chrome / barcode-wand** QA; outbound internet inside sandbox (`net::ERR_INTERNET_DISCONNECTED` for CDN fonts/scripts). |

---

## Gate Decision

**CONDITIONAL PASS** — All Stage 6 code, automated tests (`162 passed`), legacy SQLite migration check, inline script syntax checks (`12/12 OK`), and Chrome acceptance demo checks (`14/14` true + `rawTokenLeakedInServerLog: false`) passed without modifying ShopFast's branding or theme. Production promotion remains conditional on running the suite and concurrent checkout/stock stress tests on **real PostgreSQL** and performing physical mobile/scanner testing.

---

## 1. Stage 6 Objectives & Preflight Summary

- Fixed **`AUD-006`** so the admin overview `Store-Wide Queue` KPI uses active settled `orders` rather than legacy `queue_tickets`.
- Extended existing `InventoryAuditLog` instead of creating a parallel inventory ledger.
- Exposed consistent **Physical / Reserved / Available** stock semantics (`Product.stock_qty` = `available_stock`; `reserved_stock` = sum of quantities in unpaid `PENDING` non-cancelled orders with `stock_released_at IS NULL`; `physical_stock = available_stock + reserved_stock`).
- Preserved single-store architecture, demo-only payment mode, backend counter assignment authority, all prior Stage 1–5 reports, and `docs/archive/` moves.

## 2. Files Changed (Stage 6)

**New files:**
- [product_price_history.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/product_price_history.py) — append-only `ProductPriceHistory` model.
- [inventory_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/inventory_service.py) — shared `record_stock_movement`, `record_price_change`, `get_reserved_stock_map`.
- [test_stage6_inventory_reliability.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage6_inventory_reliability.py) — 5 focused Stage 6 regression tests (including legacy SQLite migration).
- [SHOPFAST_STAGE_6_INVENTORY_RELIABILITY_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_6_INVENTORY_RELIABILITY_REPORT.md) — this report.

**Modified files:**
- [inventory_audit_log.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/inventory_audit_log.py) — added `movement_type`, `order_number`, `idempotency_key`.
- [models/__init__.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/__init__.py) — exported `ProductPriceHistory`.
- [config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py) — added `LOW_STOCK_THRESHOLD: int = 10`.
- [init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py) — registered `ProductPriceHistory`, additive column migrations for `inventory_audit_logs.{movement_type,order_number,idempotency_key}`, partial unique index `uq_inventory_audit_idempotency_key` (`WHERE idempotency_key IS NOT NULL`).
- [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) — fixed `AUD-006` (`active_queue_length` counts `payment_status IN settled`, `is_verified_by_cashier = False`, `verification_status NOT IN ('CANCELLED', 'CLEARED')`).
- [orchestration_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/orchestration_service.py) — atomic `UPDATE ... WHERE stock_released_at IS NULL RETURNING id` claim in `expire_stale_reservations()`, logging `RESERVATION_EXPIRED` once; paid orders excluded.
- [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) — logs `RESERVATION_CREATED` (deferred) or `SALE_DEDUCTED` (immediate) on order creation.
- [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) — logs zero-delta `SALE_FINALIZED` reading current `Product.stock_qty` (prevents double deduction).
- [products.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/products.py) — logs `INITIAL_STOCK`, `MANUAL_INCREASE`/`MANUAL_DECREASE`, and `record_price_change()` on upsert.
- [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) — added `/products/export-csv`, `/products/import-csv` (accepts `stock_qty` or `available_stock`), `/products/inventory-summary`, `/products/{barcode}/reconcile`, `/products/{barcode}/history`, `idempotency_key` on `adjust-stock`, `movement_type` filter on `inventory/audit-logs`, `INITIAL_STOCK` on create, price/stock logging on `PUT`/`PATCH`, atomic `claimed_release` + `REFUND_RESTORED` on refund; fixed `_csv_safe` Python syntax typo (`s = "" if v is None else str(v)`).
- [admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) — upgraded `tab-catalog` using existing CSS classes/theme (Physical/Reserved/Available columns, `Reserved Only` checkbox, `Export CSV` / `Import CSV` buttons, `Adjust Stock` sends per-open UUID idempotency key, `Reconcile` modal, `History` modal showing Stock Movements + Price History, `Movement Type` filter + `Order #` in audit table, `escHtml()` everywhere).

## 3. Database Changes & Migration Safety

- **Additive table:** `product_price_history` (`id`, `product_id`, `barcode`, `product_name`, `previous_price`, `new_price`, `reason`, `actor_user_id`, `actor_username`, `created_at`).
- **Additive columns on `inventory_audit_logs`:** `movement_type`, `order_number`, `idempotency_key` (existing pre-Stage-6 rows preserved intact).
- **Additive partial unique index:** `uq_inventory_audit_idempotency_key` on `inventory_audit_logs (idempotency_key) WHERE idempotency_key IS NOT NULL`.
- **Legacy migration test:** `test_stage6_legacy_sqlite_migration` starts from a pre-Stage-6 SQLite `inventory_audit_logs` table with an existing row, runs `init_db()`, and asserts new columns, index, `product_price_history` table, and preservation of the existing row.
- Local repo `fastshop.db` was never reset or overwritten; all tests and Chrome demos used isolated `/tmp/*.db` files.

## 4. API Changes & RBAC

All new/updated admin endpoints require `require_store_admin` (`401` unauthenticated, `403` customer & counter staff):
- `GET /api/v1/admin/products/inventory-summary` — filters: `search`, `low_stock`, `out_of_stock`, `reserved_only`, `threshold`. Returns `available_stock`, `reserved_stock`, `physical_stock`, `needs_reconciliation`, `low_stock_threshold`, `stock_status`.
- `POST /api/v1/admin/products/{barcode}/adjust-stock` — optional `idempotency_key`; replays return `idempotent_replay: true` without creating a second audit row.
- `POST /api/v1/admin/products/{barcode}/reconcile` — requires `observed_physical_stock >= 0`, `reason >= 3` chars, optional `expected_current_stock`. Returns `409` if `reserved_stock > 0` or `expected_current_stock != current`.
- `GET /api/v1/admin/products/{barcode}/history` — returns append-only `stock_movements` and `price_history`.
- `GET /api/v1/admin/inventory/audit-logs` — added `movement_type` query filter; includes `movement_type` and `order_number`.
- `GET /api/v1/admin/products/export-csv` — formula-safe (`'` prefix for `=`, `+`, `-`, `@`, `\t`, `\r`), no secrets, includes `physical_stock`, `reserved_stock`, `available_stock`.
- `POST /api/v1/admin/products/import-csv` — atomic row-level validation (`400` writes 0 rows), returns `409` listing `existing_barcodes` unless `confirm_updates=true`, accepts `stock_qty` or `available_stock` for round-trip compatibility, emits `INITIAL_STOCK`/`CSV_IMPORT` and `ProductPriceHistory`.

## 5. Inventory Lifecycle & Consistency Guarantees

| Operation | Record(s) Changed | Atomic / Duplicate Guard | Audit Movement Type |
|---|---|---|---|
| Create product / CSV insert | `products`, `inventory_audit_logs` | Unique barcode | `INITIAL_STOCK` |
| Direct edit / manual adjust | `products`, `inventory_audit_logs`, optional `product_price_history` | Non-negative check; `idempotency_key` unique partial index on `adjust-stock`; PG `FOR UPDATE` | `MANUAL_INCREASE` / `MANUAL_DECREASE` |
| Order creation (`defer_payment=True`) | `products` decrement, `orders`, `inventory_audit_logs` | Atomic conditional decrement prevents negative stock / overselling | `RESERVATION_CREATED` |
| Order creation (`defer_payment=False`) | `products` decrement, `orders`, `payments`, `inventory_audit_logs` | Atomic conditional decrement + order idempotency | `SALE_DEDUCTED` |
| Payment settlement on reserved order | `orders`, `payments`, `inventory_audit_logs` | Reads current `stock_qty`; delta `0` (no double deduction) | `SALE_FINALIZED` |
| Reservation expiry | `orders`, `products` increment, `inventory_audit_logs` | `WHERE payment_status='PENDING' AND verification_status!='CANCELLED' AND stock_released_at IS NULL RETURNING id` | `RESERVATION_EXPIRED` |
| Admin refund | `orders`, `payments`, `products` increment, `inventory_audit_logs` | Idempotent `200` on already-refunded orders + `WHERE stock_released_at IS NULL RETURNING id` | `REFUND_RESTORED` |
| Shelf reconciliation | `products`, `inventory_audit_logs` | Refuses (`409`) if `reserved_stock > 0` or stale `expected_current_stock` | `RECONCILIATION` |
| CSV confirmed update | `products`, `inventory_audit_logs`, optional `product_price_history` | All rows validated first; `confirm_updates=true` required | `CSV_IMPORT` |

## 6. AUD-006 Verification

- Before fix: `active_queue_length` queried legacy `queue_tickets`.
- After fix: counts active `orders` matching `payment_status IN SETTLED_PAYMENT_STATUSES`, `is_verified_by_cashier == False`, and `verification_status NOT IN ('CANCELLED', 'CLEARED')` — matching `orchestration_service.get_counter_workload()`.
- Verified in both pytest (`test_aud006_admin_queue_reads_active_orders_not_legacy_queue_tickets`) and Chrome (`5` injected legacy `queue_tickets` rows ignored: `0` initially → `2` with 2 paid + 1 unpaid order → `0` after clearing both paid orders).

## 7. Automated Test Results

- **Python syntax check (`py_compile`):** All 10 Stage 6 Python files passed (exit code `0`).
- **Inline JS check (`vm.Script`):** `frontend/index.html` (4), `frontend/staff.html` (5), `frontend/admin.html` (3) — **TOTAL: 12 inline scripts syntax OK**.
- **Full backend pytest suite** (`cd backend && rm -f /tmp/shopfast_s6_full.db && DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_s6_full.db ../.venv/bin/python -m pytest -q`):
  - **`162 passed, 24 warnings in 102.71s (0:01:42)`** (0 failed, 0 skipped; up from `157` in Stage 5).
  - Warnings are pre-existing Starlette/SQLAlchemy deprecation notices.
- **5 new Stage 6 tests in [test_stage6_inventory_reliability.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage6_inventory_reliability.py):**
  1. `test_aud006_admin_queue_reads_active_orders_not_legacy_queue_tickets` — **PASS**
  2. `test_stage6_stock_ledger_idempotency_refund_and_physical_reserved_available` — **PASS**
  3. `test_stage6_concurrent_reservations_prevent_overselling_and_expiry_runs_once` — **PASS**
  4. `test_stage6_price_history_csv_import_export_and_rbac` — **PASS**
  5. `test_stage6_legacy_sqlite_migration` — **PASS**

### Failures Encountered & Fixed During Stage 6 Verification
1. `_csv_safe` typo in `admin.py` (invalid `??` operator) → fixed to `s = "" if v is None else str(v)`.
2. `test_aud006` and `stage6_chrome_demo.js` initially referenced nonexistent `QueueTicket` column names → corrected to real schema (`ticket_number`, `customer_name`, `counter_id`, `items_count`, `estimated_wait_seconds`, `status`).
3. `test_stage6_stock_ledger...` initially asserted `400` on duplicate refund → updated to assert the existing intentional idempotent `200` (`SIMULATED_REFUNDED`/`REFUNDED`) plus `types.count("REFUND_RESTORED") == 1` and stock restored exactly once.
4. `test_stage6_concurrent_reservations...` and `stage6_chrome_demo.js` initially wrote dynamic `payment_expires_at` instead of DB column `reservation_expires_at` → corrected to `reservation_expires_at`.
5. Two new Stage 6 tests left unsettled paid orders in the shared test DB, shifting auto-assigned counter in `test_bug4_websockets_require_auth_and_enforce_role_and_ownership` → refunded those test orders at the end of the two Stage 6 tests without modifying `test_bug4` or weakening any existing test.

## 8. Chrome Acceptance Demo Results

Ran `scanner-bench/stage6_chrome_demo.js` (isolated `/tmp/shopfast_s6_chrome.db`, port `8028`, headless Chromium **`161.0.8219.4`**):

- `aud006IgnoresLegacyQueueTickets`: **`true`** (`"0"` despite 5 injected `queue_tickets`)
- `historicalPricePreserved`: **`true`** (order kept `₹50.00` after edit to `₹65.00`)
- `concurrentOversellPrevented`: **`true`** (`5` concurrent shoppers vs stock `2` → `winners: 2, rejected400: 3`)
- `reservedColumnVisible`: **`true`** (`S6SCARCE` shown under `Reserved Only` with `Physical: 2, Reserved: 2, Available: 0, OUT OF STOCK`)
- `reconcileBlockedWhileReserved`: **`true`** (`409` banner shown cleanly in modal)
- `winnerDemoPaid`: **`true`**
- `aud006MatchesTwoSettledOrders`: **`true`** (`"2"` with 2 paid + 1 unpaid)
- `onlyUnpaidExpired`: **`true`** (paid order protected even with past `reservation_expires_at`)
- `reconcileSucceededAfterExpiry`: **`true`** (`available_stock: 3, reserved_stock: 0`)
- `historyShowsMovementsAndPrice`: **`true`** (`INITIAL_STOCK`, `SALE_DEDUCTED`, `₹50.00 → ₹65.00`)
- `csvExportSafeAndComplete`: **`true`** (`'=SUM(1,1) Demo Juice`, `physical_stock,reserved_stock,available_stock`, no `pin_hash`)
- `invalidCsvRejectedWithRowErrors`: **`true`** (`Row 2` validation error, 0 rows written)
- `validCsvImported`: **`true`** (`1 created`)
- `aud006QueueReturnsToZero`: **`true`** (after staff verification cleared both paid orders)
- `rawTokenLeakedInServerLog`: **`false`**
- `pageErrors`: **`[]`** (expected test-induced responses: `409` on blocked reconcile, `400` on invalid CSV; plus offline sandbox `net::ERR_INTERNET_DISCONNECTED` for CDN resources)

## 9. Responsive Viewport Checks (`tab-catalog`)

| Viewport | `scrollWidth` | `clientWidth` | `overflowPx` | Result |
|---|---:|---:|---:|---|
| `1440×900` | 1440 | 1440 | 0 | PASS |
| `1366×768` | 1366 | 1366 | 0 | PASS |
| `768×1024` | 768 | 768 | 0 | PASS |
| `390×844` | 390 | 390 | 0 | PASS |
| `360×800` | 360 | 360 | 0 | PASS |

## 10. Visual Evidence (Screenshots)

Saved in [docs/qa/stage6-inventory/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/) and visually inspected:
- [01_admin_overview_queue.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/01_admin_overview_queue.png) — `Store-Wide Queue: 2`, `Demo Volume: ₹141.45`, `Low / Out Stock: 2 / 1` matching DB.
- [02_admin_catalog_reserved.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/02_admin_catalog_reserved.png) — `Reserved Only` filter showing `Physical: 2`, `Reserved: 2`, `Available: 0`, movement ledger with `Movement Type` & `Order #`.
- [03_admin_reconcile_blocked.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/03_admin_reconcile_blocked.png) — `Reconcile Stock` modal displaying `409` active-reservation block.
- [04_admin_product_history.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/04_admin_product_history.png) — `History` modal displaying Stock Movement Ledger + Price Change History (`₹50.00 → ₹65.00`).
- [05_admin_csv_import.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/05_admin_csv_import.png) — `Import Products from CSV` modal (`Imported cleanly: 1 created, 0 updated.`).
- [06_admin_catalog_mobile_390.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/06_admin_catalog_mobile_390.png) — `390×844` layout with `0px` horizontal overflow.
- [stage6_chrome_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage6-inventory/stage6_chrome_results.json)

## 11. Defect Register

| ID | Severity | Status | Summary |
|---|---|---|---|
| `AUD-006` | P3 | **FIXED** | Admin overview `Store-Wide Queue` now counts settled active `orders` instead of legacy `queue_tickets`. |
| `S6-SYN-001` | P1 | **FIXED** | Invalid JS `??` syntax in `admin.py` `_csv_safe` replaced with valid Python. |
| `AUD-007` | P3 | OPEN (pre-existing) | Minor cosmetic items carried forward: `BUG-011` overlapping horizontal toast stack when bursts of WS events fire (seen in `01_admin_overview_queue.png`), `OUT OF STOCK` badge wraps onto 2 lines inside narrow desktop column (`02_admin_catalog_reserved.png`), narrow `#catalogSearchInput` placeholder truncation next to 3 checkboxes, `BUG-013` `"1 Items"` grammar, `BUG-014` `UPC-E` JS decoder limit, `BUG-015` two seed check digits. |

## 12. Security & Data-Safety Notes

- All Stage 6 `/admin/*` endpoints enforce `require_store_admin` (tested `403` for customer & counter staff).
- CSV export neutralizes spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r` prefixed with `'`) and excludes credential fields (`pin_hash`, `password`).
- CSV import parses & validates all rows strictly before any DB write and requires explicit `confirm_updates=true` before modifying existing barcodes.
- All dynamic values rendered in `tab-catalog` and modals pass through `escHtml()`.
- No passwords, PINs, database URLs, or bearer tokens are logged or committed (`rawTokenLeakedInServerLog: false`).

## 13. PostgreSQL Verification Status

- **NOT RUN locally.** Neither `psql`, `postgres`, nor `docker` is installed in this environment.
- Before production deployment, run `init_db()` (empty + upgraded DB), the full pytest suite, `uq_inventory_audit_idempotency_key`, and concurrent reservation/refund/reconciliation stress tests on real PostgreSQL (e.g., Neon or Render Postgres).

## 14. Production Risks & Limitations

1. **Unverified PostgreSQL concurrency:** SQLite passes single-process tests, but multi-worker production must run on PostgreSQL.
2. **Physical hardware & store Wi-Fi untested:** iPhone Safari, Android Chrome, and USB barcode wands require manual verification per [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md).
3. **Offline CDN assets:** Self-host `html5-qrcode` and fonts before cold offline store usage.
4. **WS query-string tokens:** Redacted in logs, though short-lived WS tickets/cookies remain stronger long-term.

## 15. Next Steps Requiring Owner Approval

1. Review the uncommitted diff on `feat/counter-authority-sync` (base `a4dd90a`). Do **not** push until approved (Render auto-deploys `main`).
2. Run staging **PostgreSQL** migration + full pytest + concurrent checkout/inventory verification.
3. Run physical mobile/scanner QA using [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md).
4. Explicitly approve before starting any Stage 7 work, commit, push, merge, or deploy.
