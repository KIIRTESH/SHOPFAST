# Fixes Applied & Regression Test Coverage (Stages 1–10)

All remediation changes were implemented minimally without adding dependencies, redesigning UI screens, or touching production data. All changes remain uncommitted on branch `feat/counter-authority-sync` (`a4dd90a`).

---

## 1. Stabilization Fixes & Regression Mapping (`BUG-STAB-001`–`005`)

| Defect ID | Modified File(s) | Exact Behavioral Change | Automated Verification |
|---|---|---|---|
| **BUG-STAB-001** | [carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py#L100-L120) (`_load_cart_items_read`, `update_cart_item_quantity`) | `_load_cart_items_read()` batches live `Product` lookup by barcode, refreshes `unit_price`, `product_name`, `category`, `icon`, and sets `stock_qty = 0` when inactive/missing instead of fake `99`. `PATCH` rejects `quantity > 0` for inactive/missing SKUs with `400`, while keeping `quantity == 0` removal allowed. | `test_bug_stab_001_cart_sync_live_product_and_blocks_inactive_patch`, Chrome `livePriceSyncedTo30: true` |
| **BUG-STAB-002** | [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) (`refund_transaction`), [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py#L958-L964) (`get_transactions`) | `refund_transaction` now acquires `get_counter_lock(db)` + PostgreSQL `.with_for_update()` on `Order` and sorted `order.items` `Product` rows prior to `commit()` (releasing lock before broadcasts). `get_transactions(status="PENDING")` excludes `Order.verification_status == "CANCELLED"` and `CANCELLED`/`FAILED`/refunded `payment_status` values. | `test_bug_stab_002_admin_pending_filter_excludes_cancelled_and_refund_concurrent_with_adjust` |
| **BUG-STAB-003** | [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py#L1597-L1885) (`list_admin_customers`, `list_admin_sessions`, `list_admin_carts`) | Removed `expire_stale_sessions(db)` + `await db.commit()` write side effects from all three read-only Admin `GET` handlers. | `test_bug_stab_003_admin_get_endpoints_do_not_mutate_sessions` |
| **BUG-STAB-004** | [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) (`setCartFromServer`, `_enqueueCartOp`, `addProductToCart`, `changeItemQuantity`, `deleteCartItem`, `processCustomerCheckout`) | Added serialized `_enqueueCartOp()` + `_cartStateGen` rollback guard around cart CRUD ops; cleared `state.pendingPaymentOrder` and `clearPendingCheckoutKey()` on non-retryable `400`/`404`/`409` `/pay` failures. | `test_bug_stab_004_customer_checkout_and_cart_concurrency_guards`, Chrome `serializedQtyIs3: true`, `stalePendingOrderRecoveredAndPaid: true` |
| **BUG-STAB-005** | [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html), [frontend/admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) | Replaced broken `switchTab` with `switchStaffTab('tab-verify')` in `staffLogout()`; invoked `finishAndResetVerification()` on `ORDER_REASSIGNED`/`ORDER_UNASSIGNED`; stopped `localInst` camera cleanly if stopped mid-`start()`; cleared `adminWsTimer`, `state.user`, and `#adminWsStatus` in `adminLogout()`; guarded `refundOrderPrompt()` with `refundInFlight`. | `test_bug_stab_005_staff_and_admin_portal_cleanup_and_guards`, Chrome `adminLogout` & `staffLogout` checks |

---

## 2. Prior Independent Audit Fixes Retained (`BUG-IND-001`–`006` in [test_final_independent_audit.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_final_independent_audit.py))

1. **`BUG-IND-001` (`main.py`):** `_ensure_single_worker()` hard-fails `WEB_CONCURRENCY != 1`.
2. **`BUG-IND-002` (`core/money.py`, `schemas/cart.py`, `orders.py`, `payments.py`, `admin.py`, `shopping_session_service.py`, `index.html`):** Shared `Decimal` `ROUND_HALF_UP` + UI integer-paise fallback.
3. **`BUG-IND-003` (`admin.html`, `staff.html`, `index.html`):** Escaped all dynamic HTML sinks (`escHtml` / `escapeHtml`).
4. **`BUG-IND-004` (`main.py`, `config.py`):** Removed `*.onrender.com` credentialed CORS regex.
5. **`BUG-IND-005` (`orders.py`, `admin_service.py`):** Merged duplicate barcodes on order create; replaced substring `%...%` `lookup_order` with exact match.
6. **`BUG-IND-006` (`products.py`, `auth.py`, `staff.py`, `admin.py`, `schemas/admin.py`, `core/auth.py`):** Numeric guard on 12-char barcode lookup, sibling session revocation on PIN change, leading-whitespace CSV formula escaping, and strict `Literal["staff", "admin"]` on `StaffCreateRequest.role`.
