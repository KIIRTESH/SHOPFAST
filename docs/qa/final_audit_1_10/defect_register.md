# Defect Register — Independent Audit (Stages 1–10)

Severity Scale: **P0** (data corruption / severe security / payment-stock failure), **P1** (major workflow or authorization defect), **P2** (significant defect with workaround / environment gap), **P3** (minor/cosmetic).

---

## 1. Fixed P1 Defects Discovered During Independent Audit

### `BUG-IND-001` — Multi-Worker Startup (`WEB_CONCURRENCY > 1`) Not Rejected Despite Process-Local WebSockets
- **Severity:** **P1**
- **File & Function:** [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) — `lifespan()` / `_ensure_single_worker()`
- **Reproduction Steps:** Export `WEB_CONCURRENCY=2` and start `uvicorn app.main:app` or enter `app.router.lifespan_context(app)`.
- **Expected Result:** Startup must abort cleanly while `ConnectionManager` uses process-local in-memory rooms (preventing split-brain WebSocket delivery).
- **Actual Result:** Stage 10 only emitted `logger.warning(...)`, allowing multiple workers to boot and silently drop cross-worker WebSocket broadcasts.
- **Root Cause:** Non-fatal warning inside `lifespan` without raising an exception or rejecting non-1 worker configurations.
- **Fix Applied:** Extracted `_ensure_single_worker()` called both at module import and at the top of `lifespan()`, raising `RuntimeError("Single worker required...")` on non-integer or `!= 1` values.
- **Regression Test:** `test_bug_ind_001_multiworker_web_concurrency_rejected` ([test_final_independent_audit.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_final_independent_audit.py)) + empirical Uvicorn subprocess test (`multiWorkerRejected: true` in [final_audit_chrome_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/final_audit_1_10/final_audit_chrome_results.json)).
- **Remaining Risk:** Starting Uvicorn with CLI `--workers 2` without `WEB_CONCURRENCY` still fails in workers at `lifespan` (`STARTUP_FAILURE`), though `Multiprocess` parent exits `0`; Render uses default single-worker command.

### `BUG-IND-002` — Binary Float & Banker's Rounding Divergences in Tax, Cart, Order, Payment, and Customer UI
- **Severity:** **P1**
- **Files & Functions:** [backend/app/schemas/cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py) (`CartRead`), [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) (`create_order`), [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) (`_recalculate_order_total`), [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) (`_summarize_admin_cart`), [shopping_session_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/shopping_session_service.py) (`serialize_shopping_session`), [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) (`calculateTotals`)
- **Reproduction Steps:** Order `2 × ₹42.65` (`subtotal = ₹85.30`): exact `5%` GST = `4.265` (`₹4.27` commercial half-up). Across `₹0.01–₹200.00`, Python float `round()` diverged `229` times and JS float `Math.round()` diverged `26` times; `orders.py` summed unrounded line items while `payments.py` summed rounded line items.
- **Expected Result:** Uniform commercial `Decimal` `ROUND_HALF_UP` across every server module and exact matching integer-paise math on frontend fallback.
- **Actual Result:** Client vs Server and Python `orders.py` vs `payments.py` diverged by `₹0.01` on affected fractional subtotals.
- **Root Cause:** Duplicated inline `float` `round(..., 2)` math using IEEE-754 binary representations + `ROUND_HALF_EVEN`.
- **Fix Applied:** Created shared [backend/app/core/money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py) (`Decimal` + `ROUND_HALF_UP`) used by all 5 backend locations + integer-paise fallback in `frontend/index.html` `calculateTotals()`. Verified **`0`** mismatches across all `20,000` amounts `₹0.01–₹200.00`.
- **Regression Test:** `test_bug_ind_002_decimal_gst_and_rounding_accuracy` + full Chrome order (`₹74.57`).
- **Remaining Risk:** ORM monetary columns remain SQL `FLOAT` and GST assumes a uniform `5%` demo rate (`BUG-IND-007`).

### `BUG-IND-003` — Stored XSS via Unescaped Customer, Product, Counter, and Staff Fields in `innerHTML`
- **Severity:** **P1**
- **Files & Functions:** [frontend/admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) (`loadOverviewData`, `loadTransactionsData`, `viewAdminOrderReceipt`, `loadCountersMonitorData`, `loadStaffManagementData`), [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html) (`renderQueueChips`, `renderActiveVerification`, `renderCustomerCleared`, `loadStaffDashboard`, `loadStaffTransactions`, `viewReceipt`), [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) (`openOrderDetail`, `render`, `openVisualBarcodesModal`)
- **Reproduction Steps:** Register customer with `display_name = 'Mall<img src=x onerror="window.__xssFired=true">Shopper'`, place an order, and open Staff POS / Admin Dashboard transactions and order modal.
- **Expected Result:** Text rendered safely as literal characters with zero script execution.
- **Actual Result:** Raw HTML tags interpolated into `innerHTML`, firing arbitrary script inside privileged Admin/Staff sessions (`localStorage` bearer tokens).
- **Root Cause:** Template literal sinks omitted `escHtml(...)` / `escapeHtml(...)` on dynamic identifiers, names, icons, and order details.
- **Fix Applied:** Applied HTML escaping uniformly across every affected template literal render and inline handler argument in `admin.html`, `staff.html`, and `index.html`.
- **Regression Test:** `test_bug_ind_003_no_unescaped_xss_sinks_in_portals` + Playwright exploit check (`adminXssBlocked: true`, `staffXssBlocked: true`, `xssExecuted: false`).
- **Remaining Risk:** Enforce Content-Security-Policy (CSP) once CDN script usage is eliminated or hashed.

### `BUG-IND-004` — Blanket Multi-Tenant PaaS CORS Regex (`*.onrender.com`) with `allow_credentials=True`
- **Severity:** **P1**
- **File & Function:** [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) — `CORSMiddleware`
- **Reproduction Steps:** Send `OPTIONS /api/v1/products` with `Origin: https://attacker-evil-app.onrender.com`.
- **Expected Result:** Untrusted third-party `.onrender.com` origins must NOT receive `Access-Control-Allow-Origin` echoed back with `Access-Control-Allow-Credentials: true`.
- **Actual Result:** Blanket regex `r"^https://.*\.onrender\.com$"` matched any third-party Render service.
- **Root Cause:** Wildcard subdomain regex trusted an entire shared PaaS hosting domain.
- **Fix Applied:** Removed `allow_origin_regex`, retained explicit `settings.CORS_ORIGINS` (adding `https://shopfast-wx6m.onrender.com` to [config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py) defaults), and narrowed `allow_methods`.
- **Regression Test:** `test_bug_ind_004_cors_rejects_arbitrary_onrender_subdomain`.
- **Remaining Risk:** None if operators set explicit origins via `CORS_ORIGINS`.

### `BUG-IND-005` — Duplicate Barcodes in Order Creation Break Staff Verification & Wildcard Substring Lookup Hijacks Orders
- **Severity:** **P1**
- **Files & Functions:** [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) (`create_order`), [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) (`lookup_order`)
- **Reproduction Steps:** (a) Submit `OrderCreate.items` with two entries for barcode `8901719128608`, then cashier scans twice via `/staff/verify/scan`. (b) Call `POST /staff/verify/lookup` with `token_or_order_number: "FS-"`.
- **Expected Result:** (a) Canonical barcode quantities coalesce into one `OrderItem` so verification succeeds cleanly. (b) Ambiguous substrings return `404 Not Found`.
- **Actual Result:** (a) Two `OrderItem` rows created; `scan_physical_item()` matched only row 1 and flagged scan #2 `OVER_SCANNED`, preventing exit clearance permanently. (b) `ilike(f"%{order_num}%")` returned an arbitrary unrelated order and switched it to `IN_PROGRESS`.
- **Root Cause:** Unmerged payload lines before `OrderItem` insertion, plus unanchored `%...%` substring SQL query in `lookup_order()`.
- **Fix Applied:** Validate all quantities and resolve canonical barcodes to coalesce duplicates before atomic stock decrement in `orders.py`; replace `.ilike("%...%")` with case-insensitive exact match (`order_num` / `FS-{order_num}`) in `admin_service.py`.
- **Regression Test:** `test_bug_ind_005_duplicate_barcodes_merge_and_no_wildcard_lookup`.
- **Remaining Risk:** Resolved.

### `BUG-IND-006` — SQL `LIKE` Wildcard Barcode Fallback, Unrevoked Sibling Sessions on PIN Change, Whitespace CSV Formula Bypass, Unconstrained Staff Role
- **Severity:** **P1**
- **Files & Functions:** [products.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/products.py) (`find_active_product_by_barcode`), [auth.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/auth.py) (`change_pin`), [staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py) (`staff_change_pin`), [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) (`admin_change_pin`, `export_products_csv`), [schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py) (`StaffCreateRequest`), [core/auth.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/auth.py) (`revoke_other_sessions`)
- **Reproduction Steps:** `GET /api/v1/products/barcode/____________`; log in twice -> change PIN on token 1 -> check token 2; export product named `" =SUM(1,1)"`; submit `role: "customer"` to `POST /admin/staff`.
- **Expected Result:** `404` on wildcard string; token 2 returns `401` after PIN change; CSV escapes leading-whitespace formula; `POST /admin/staff` returns `422` on non-staff/admin roles.
- **Actual Result:** Returned a seeded product (`200`), left token 2 valid (`200`), omitted `'` on leading space before `=`, and allowed creating `role="customer"` via `/admin/staff`.
- **Root Cause:** Missing `.isdigit()` & exact length guard on 12-char fallback; missing sibling session cleanup on PIN change; `_csv_safe` checked `s[0]` without checking `s.lstrip()`; unconstrained `str` type for `StaffCreateRequest.role`.
- **Fix Applied:** Fixed all four guards cleanly with shared `revoke_other_sessions()` helper.
- **Regression Test:** `test_bug_ind_006_wildcard_barcode_session_revocation_csv_and_staff_role`.
- **Remaining Risk:** Resolved.

---

## 2. Documented P2 / P3 Defects & Open Prerequisites (Unmodified by Design)

| ID | Severity | Area & Location | Finding & Rationale Kept Documented |
|---|---|---|---|
| **BUG-IND-007** | **P2** | [models/order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/order.py), [money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py) | Uniform `5%` GST + flat `₹15` (`> ₹50`) demo rule lacks per-SKU HSN/GST slab classification (`0%/5%/12%/18%`) and uses SQL `FLOAT` columns (`NUMERIC(12,2)` needed before real money). Intentionally left unchanged pending tax-classification policy. |
| **BUG-IND-008** | **P2** | [auth.py:34–58](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/auth.py#L34-L58) | `/auth/guest` and `/auth/register` lack rate limiting; `_LOGIN_FAILURES` keys on `(request.client.host, username)` without total-key cap (behind Render proxy shared IP or high-cardinality random usernames). |
| **BUG-IND-009** | **P2** | [orders.py:390](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py#L390), [admin.py:1600,1834](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py#L1600) | Legacy `GET /orders/{n}/qr-image?token=...` still accepts URL query tokens (frontend now sends `Authorization: Bearer`); `GET /admin/customers`, `/sessions`, `/carts` commit `expire_stale_sessions()` housekeeping inside read handlers. |
| **BUG-IND-010** | **P2** | [init_db.py:24–58](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py#L24-L58) | `10` of `23` seeded `SEED_PRODUCTS` lack valid GS1 check digits (`8` are 12-digit legacy strings). Catalog should use verified GS1 physical SKUs for pilot. |
| **BUG-IND-011** | **P2** | [models/base.py:13](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/base.py#L13) vs [order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/order.py) & [admin_service.py:854](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py#L854) | Mixed `DateTime(timezone=True)` (`TimestampMixin`) vs naive `DateTime` columns, plus `date.today()` local server timezone day filter in `get_analytics()`/`get_transactions()`. Requires verification on live PostgreSQL (**`NOT TESTED`** locally). |
| **BUG-IND-012** | **P2 Blocker** | Local Container Environment | Live PostgreSQL (`psql`/`pg_dump`), managed PG snapshots, and physical devices (iPhone Safari/PWA, Android Chrome/Samsung Internet/PWA, USB/Bluetooth scanners, store glare/Wi-Fi) are **`NOT TESTED`**. |
| **BUG-IND-013** | **P3** | [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) (`qrcodejs`, `JsBarcode`, Google Fonts) | Visual QR fallback SVG/DOM & font styles degrade cleanly to system fonts and server `/qr-image` PNG when external CDN access is offline. |
