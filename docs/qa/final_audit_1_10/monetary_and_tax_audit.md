# Monetary & GST Audit (Stages 1–10)

---

## 1. Real Defect Found & Remediated (`BUG-IND-002`)

Prior to this independent audit, SHOPFAST duplicated inline binary `float` (`round(x, 2)`) formulas across five backend files (`cart.py`, `orders.py`, `payments.py`, `admin.py`, `shopping_session_service.py`) and used unscaled float multiplication inside `frontend/index.html`:
- Python `round(float * 0.05, 2)` applies IEEE-754 binary approximation + `ROUND_HALF_EVEN` (banker's rounding), yielding **`229` mismatches** across `₹0.01–₹200.00` compared to commercial `ROUND_HALF_UP` (e.g., `₹85.30 * 5% = 4.265` rounded to `₹4.26` instead of `₹4.27`; `₹2.50 * 5% = 0.125` rounded to `₹0.12` instead of `₹0.13`).
- `orders.py` summed unrounded `unit_price * quantity` products before rounding total, whereas `payments.py` rounded each line total before summing.
- `frontend/index.html` `Math.round(subtotal * 0.05 * 100) / 100` exhibited **`26` float mismatches** across `₹0.01–₹200.00`.

### Fix Applied & Verified
1. Created single authoritative module [backend/app/core/money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py) using `Decimal(str(...))` + `ROUND_HALF_UP` (`calc_line_total`, `calc_basket_totals`, `round_money`).
2. Updated [schemas/cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/cart.py), [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py), [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py), [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), and [shopping_session_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/shopping_session_service.py) to use `calc_basket_totals` / `calc_line_total`.
3. Updated [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) `calculateTotals()` fallback to exact integer-paise arithmetic (`Math.round((subPaise * 5) / 100)`).
4. **Verification:** Automated Node + Python exhaustive sweep confirmed **`0` discrepancies across all `20,000` tested subtotal amounts (`₹0.01`–`₹200.00`)**, plus `test_bug_ind_002_decimal_gst_and_rounding_accuracy` (`2 × ₹42.65 = ₹85.30` -> `₹4.27` tax `- ₹15.00` promo = `₹74.57` across Cart, Order, Payment, and Chrome UI).

---

## 2. End-to-End Monetary Workflow Integrity

| Flow / Boundary | Verified Behaviour | Status |
|---|---|---|
| **Server Authoritative Pricing** | Customer `unit_price` in `OrderCreate.items` and client total fields are ignored (`create_order()` fetches `Product.price` from DB; `pay_demo_order()` recalculates from persisted `OrderItem` rows). Verified via `unit_price=0.01` tamper attempts returning full DB totals (`₹96.30` / `₹74.57`). | **`PASS`** |
| **Promo Discount Consistency** | `₹15.00` discount applied ONLY when `item_count > 0` and `subtotal > ₹50.00`, floored cleanly at `₹0.00`. Consistent across Cart, Order, Payment, Admin cart monitor, Session summary, and Customer UI. | **`PASS`** |
| **Historical Price Snapshot** | `OrderItem.unit_price` & `OrderItem.total_price` snapshot purchase-time prices; subsequent catalog edits append to `product_price_history` without mutating existing orders/receipts/analytics. | **`PASS`** |
| **Demo vs Real Revenue Reporting** | `Order.payment_mode` = `"DEMO"`, `Payment.payment_reference` = `DEMO-...`. Admin `/analytics` & `/business-analytics` return `real_payment_volume: 0.0` separately from `demo_payment_volume`, excluding pending, failed, cancelled, and refunded orders. | **`PASS`** |
| **Refund Integrity** | Refund marks `SIMULATED_REFUNDED` / `CANCELLED`, excludes order from active volume, and restores stock atomically once. | **`PASS`** |

---

## 3. Uniform `5%` GST Requirement & Real-Retail Limitations (`BUG-IND-007`)

- **Current Limitation:** SHOPFAST applies a **uniform `5%` GST** across all SKUs without per-product tax slabs or HSN codes (`Product` model has no `tax_rate`, `hsn_code`, or `tax_inclusive` field), and stores columns as SQL `FLOAT` rather than fixed-point `NUMERIC(12, 2)`.
- **Suitability:** Adequate ONLY for clearly labelled **Demo / Simulated Pilot** receipts when pilot SKUs are scoped accordingly.
- **Required Before Any Real Financial Settlement:**
  1. Introduce explicit SKU-level GST classification (`0%`, `5%`, `12%`, `18%`, `28%`, `HSN` code, tax-inclusive vs tax-exclusive pricing policy approved by store finance/tax counsel).
  2. Migrate monetary DB columns from `Float` to `Numeric(12, 2)` with integer-paise/Decimal storage.
