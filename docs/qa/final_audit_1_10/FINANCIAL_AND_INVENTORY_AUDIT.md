# Financial & Inventory Audit (Stages 1–10)

---

## 1. Monetary Math, Pricing Authority & Demo GST Rules

| Monetary Invariant | Implementation & Verification | Status |
|---|---|---|
| **Exact `Decimal` `ROUND_HALF_UP` Arithmetic (`BUG-IND-002`)** | Single shared module [backend/app/core/money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py) (`calc_line_total`, `calc_basket_totals`, `round_money`) consumed across Cart schema (`CartRead`), Order creation (`create_order`), Payment settlement (`_recalculate_order_total`), Admin cart monitor (`_summarize_admin_cart`), and Session serialization; matched with integer-paise math in `frontend/index.html` (`calculateTotals()`). Verified `0` mismatches across `₹0.01–₹200.00` (`test_bug_ind_002_decimal_gst_and_rounding_accuracy`). | **`PASS`** |
| **Live Price & Active Status Sync in Cart (`BUG-STAB-001`)** | `_load_cart_items_read()` ([carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py#L100-L120)) refreshes live `Product` `price`, `name`, `category`, `icon`, and exposes `stock_qty = 0` for inactive/missing SKUs (replacing prior fake `99`). Chrome confirmed Cart UI updates `₹25.00 -> ₹30.00` upon reload (`livePriceSyncedTo30: true`). | **`PASS`** |
| **Tamper-Proof Order & Payment Totals** | `OrderCreate` ignores client `unit_price`/`subtotal`/`tax`/`total`, reads `Product.price` from DB, and recalculates via `calc_basket_totals`. `OrderItem` stores immutable checkout-time price snapshots; catalog edits write append-only rows to `product_price_history`. | **`PASS`** |
| **Demo vs Real Payment Accounting** | Every payment carries `payment_mode = "DEMO"`, `payment_reference = "DEMO-..."`, and status `SIMULATED_SUCCESS` / `SIMULATED_REFUNDED`. Admin `/analytics` & `/business-analytics` isolate `real_payment_volume: 0.0` separately from demo totals and exclude pending, failed, cancelled, and refunded orders. | **`PASS`** |
| **Uniform 5% Demo GST Limitation (`BUG-IND-007`)** | Current rules apply uniform `5%` GST + flat `₹15.00` promo (`> ₹50`) and store SQL `FLOAT` columns. **Not suitable for real multi-rate tax settlement** until HSN tax-slab support and `NUMERIC(12,2)` columns are migrated. | **Documented (P2)** |

---

## 2. Inventory Ledger, Reservations, Transactions Filter & Refunds

- **Three-Bucket Stock Accounting:** `Physical Stock` = `Available` (`Product.stock_qty`) + `Reserved` (active `PENDING` deferred orders). Sum of expected available + reserved invariants verified after add, order create, reservation expiry, manual adjustment, reconciliation, and refund.
- **Ledger Append-Only History:** Every create, CSV import, manual adjustment, reservation expiry, and refund writes an immutable row to `inventory_audit_logs` (`previous_stock`, `delta`, `new_stock`, actor, reason, optional unique `idempotency_key`).
- **`BUG-STAB-002` Fixed ([admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py#L958-L964)):**
  - `GET /admin/transactions?status=PENDING` now excludes `Order.verification_status == "CANCELLED"` and `payment_status` in `REFUNDED_PAYMENT_STATUSES | {"CANCELLED", "FAILED"}`.
  - `refund_transaction()` executes under `get_counter_lock(db)` + ordered `product_barcode` locking (`.with_for_update()` on PG) and single-winner `WHERE stock_released_at IS NULL` claim, guaranteeing concurrent `/refund` + `/adjust-stock` calls neither double-restore nor lose adjustments.
