# Admin & Store Operations Acceptance (Stages 1–10)

---

## 1. Admin Dashboard, Inventory & Orchestration Matrix

| Admin Feature / Boundary | Verified Behaviour & Evidence | Status |
|---|---|---|
| **Store Admin RBAC Separation** | Customer and single-counter staff blocked (`403`) from catalog pricing/edits, CSV import/export, staff management, customer directory, analytics, and counter orchestration routes (`test_admin_staff_separation.py`, `test_admin_api.py`). `StaffCreateRequest.role` now restricted (`staff` / `admin`) (`BUG-IND-006`). | **`PASS`** |
| **Overview, Active Queue (`AUD-006`) & Analytics Separation** | Store-wide queue reads active settled non-cancelled orders (not legacy `queue_tickets`). Demo payment volume stays strictly separate from `real_payment_volume: 0.0`. `LOW_STOCK_THRESHOLD` now uniformly respected across inventory summary, `low_stock=true` filter, and analytics. | **`PASS`** |
| **Physical / Reserved / Available Stock & Reconciliation** | `Stock = Available + Reserved`. `POST /admin/products/{bc}/reconcile` rejects (`409 Conflict`) while active unpaid reservations hold units (`needs_reconciliation: true`) and enforces optimistic concurrency via `expected_current_stock`. | **`PASS`** |
| **Append-Only Ledgers (Stock, Price, Assignment, Discrepancy)** | Stock adjustments require >= 3 char reason + unique `idempotency_key` (`uq_inventory_audit_idempotency_key`), preserving previous/delta/new rows; catalog/CSV price changes log immutable rows in `product_price_history`. | **`PASS`** |
| **CSV Import / Export Safety (`BUG-IND-006`)** | Export escapes formula prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`) **including leading whitespace before formula triggers** (`test_bug_ind_006...`). Import validates all rows atomically before writes, guards non-finite floats, and requires `confirm_updates=true` (`409` on overwrite). | **`PASS`** |
| **Counter Orchestration & Manual Recovery** | Supports `ACTIVE`, `BUSY`, `PAUSED`, `OFFLINE`, `MAINTENANCE`, capacity updates, `POST /orchestration/recover`, and audited manual reassignment (`OrderAssignmentLog` + `400` on missing reason or cleared orders). | **`PASS`** |
| **Customers, Sessions & Activity Timeline** | Displays guest & registered accounts, shopping session lifecycle, active carts, orders, payments, and factual stored timeline. *(Read endpoints `/admin/customers`, `/sessions`, `/carts` commit expired session cleanup opportunistically — documented as `BUG-IND-009`.)* | **`PASS`** |
| **XSS Prevention in Overview, Transactions & Staff UI (`BUG-IND-003`)** | Escaped `customer_identifier`, `product_name`, `c.name`, `username`, `display_name`, `order_number`, `payment_reference` across `admin.html`. Verified in Chrome (`adminXssBlocked: true`). | **`PASS`** |
| **Responsive Layout (`768×1024`, `1366×768`, `1440×900`)** | Verified `0px` horizontal overflow across tablet/laptop/desktop widths (`final_audit_chrome_results.json`). | **`PASS`** |
