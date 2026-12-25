# Stage 10 Financial, Tax, Discount & Checkout Accuracy Audit

Audited across [backend/app/schemas/cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py), [backend/app/api/v1/endpoints/orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py), [backend/app/api/v1/endpoints/payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py), [backend/app/api/v1/endpoints/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), [backend/app/services/shopping_session_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/shopping_session_service.py), and [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html).

---

## 1. Formula Consistency Check Across Backend & UI

- **Uniform Tax Rule Currently Implemented:** `tax_amount = round(subtotal * 0.05, 2)` (`5%` GST across all items).
- **Uniform Promo Rule Currently Implemented:** `discount_amount = 15.0 if subtotal > 50 else 0.0` (when `item_count > 0`).
- **Grand Total Rule:** `total_amount = max(0.0, round(subtotal + tax_amount - discount_amount, 2))` (`INR`, Demo simulation mode).
- **Consistency Verification (`PASS`):**
  - `CartRead` ([cart.py:42–64](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py#L42-L64)) -> `subtotal`, `tax_amount`, `discount_amount`, `total_amount`.
  - `create_order` ([orders.py:175–178](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py#L175-L178)) -> computes server-side from database `Product.price * quantity` and writes `OrderItem.unit_price` snapshot.
  - `_recalculate_order_total` & `pay_demo_order` ([payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py)) -> recomputes from persisted `order.items` before recording `Payment.amount` (ignores any client-submitted totals).
  - Customer Checkout UI ([frontend/index.html:5530–5545](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html#L5530-L5545)) -> prioritizes `state.serverTotals` from backend cart/order responses; local preview uses matching `round2(subtotal * 0.05)` and `subtotal > 50 ? 15 : 0`.

---

## 2. Tampering, Edge Cases & Refund/Reporting Accuracy

| Verification Case | Expected Behavior | Result & Evidence |
|---|---|---|
| **Server ignores tampered client prices & totals (`0.01`)** | Submitted `unit_price: 0.01` overridden by DB `Product.price`; order & payment record exact `₹96.30` for `2 × ₹25 + 1 × ₹56` (`subtotal=106`, `tax=5.30`, `discount=15.00`). | **`PASS`** (`test_s10_cart_order_payment_tax_and_rounding_consistency`) |
| **Chrome UI matches backend down to paise** | Customer buys `2 × ₹60 + 1 × ₹25 = ₹145` -> `+₹7.25 GST - ₹15.00 promo = ₹137.25`. Verified in Customer receipt (`₹137.25`), Staff verified total (`₹137.25`), and Admin Demo Payment Volume (`₹137.25`). | **`PASS`** (`stage10_staging_acceptance.js` + screenshots `01`, `02`, `03`) |
| **Historical orders stay immune to subsequent catalog price edits** | Price changes append to `product_price_history` while `OrderItem.unit_price` & `Order.total_amount` preserve purchase-time snapshot. | **`PASS`** (`test_stage6_inventory.py`) |
| **Admin Demo vs Real financial separation** | `get_admin_business_analytics()` reports `demo_payment_volume` separately and keeps `real_payment_volume: 0.0`. UI labels `"Simulated only — Real payments: ₹0.00"`. | **`PASS`** (`admin.py:2427–2473` + `03_s10_admin_overview.png`) |
| **Refund stock restoration & ledger safety** | Atomic refund restores stock once (`REFUND_RESTORED`); duplicate refund blocked (`409`); refunded orders excluded from active/settled demo totals. | **`PASS`** (`test_stage7_reliability.py`) |

---

## 3. Known Limitations / Gaps Documented Honestly (`S10-TAX-001`)

1. **No Per-SKU Tax Slab / HSN Classification:** `Product` has no `tax_rate` or `hsn_code` column (`0%` staples vs `5%`/`12%`/`18%` packaged GST goods cannot be differentiated automatically yet). During a controlled pilot, select SKUs whose prices already align with the `5%` GST rule or treat ShopFast bills clearly as simulated pilot receipts.
2. **Binary `ROUND_HALF_EVEN` Floating-Point Arithmetic:** Tax & money totals use Python `float` (`round(x, 2)`) rather than integer paise (`int`) or `Decimal(..., ROUND_HALF_UP)`. Sufficient for the demo pilot; migrate to `Numeric(12, 2)` + `Decimal` before integrating any real payment settlement or statutory tax invoicing.
