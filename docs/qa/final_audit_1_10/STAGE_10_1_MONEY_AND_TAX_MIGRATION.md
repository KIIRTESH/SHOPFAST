# Stage 10.1 Monetary Precision, Schema Migration & Tax Audit (`BUG-IND-007`)

---

## 1. Root Causes Identified

1. **SQL `Float` Columns:** Eleven persisted monetary columns across [product.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/product.py), [cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/cart.py), [order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/order.py), [payment.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/payment.py), and [product_price_history.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/product_price_history.py) still declared SQLAlchemy `Float`.
2. **Residual Python `float` / `round(..., 2)` Arithmetic:** Revenue sums, CSV import price parsing (`float()` + `round()` banker's rounding), `record_price_change()` history rounding (`42.655` rounded to `42.65` instead of `42.66`), daily analytics incremental sums, customer spend totals, and `_broadcast_cart_update()` subtotals mixed binary floats into financial paths.
3. **Frontend Float Multiplication & Odd-Paisa CGST/SGST Split ([frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html)):**
   - `(t.taxes / 2).toFixed(2)` produced uneven halves (`₹4.27` split into `₹2.14 + ₹2.14 = ₹4.28`).
   - Line fallbacks computed `item.price * item.qty` directly as binary floats instead of preserving server `item.total_price` or integer paise.
4. **Demo Tax Label Risk:** Receipt modal header displayed `"🧾 Tax Invoice & Receipt"` even though GST calculation is an unvalidated demo-only 5% rule.

---

## 2. Implemented Changes

### A. Single Canonical `MoneyNumeric` (`NUMERIC(12, 2)`) + Exact `Decimal` / Paise Helpers
- Upgraded [money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py):
  - Added `MoneyNumeric(TypeDecorator(impl=Numeric(12, 2)))` coercing binds and results cleanly through quantized `Decimal("0.01")` (`ROUND_HALF_UP`).
  - Replaced all 11 monetary SQL `Float` ORM columns with `MoneyNumeric`.
  - Added `quantize_money`, `to_paise`, `from_paise`, `parse_money` (strict `Decimal` CSV parser), `format_money`, `sum_money`, `divide_money`, `calc_line_total_decimal`, and `calc_basket_totals_decimal`.
- Updated ALL backend callers: [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py), [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py), [carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py), [products.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/products.py), [customer.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/customer.py), [staff.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/staff.py), [counters.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/counters.py), [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py), [inventory_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/inventory_service.py), [payment_events.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/payment_events.py), and [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) — zero non-time/non-speed `round(..., 2)` or `Float` columns remain.

### B. Safe, Non-Destructive Historical Migration Strategy ([init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py))
- Added missing `products.description`, `category`, `icon`, and `is_active` additive column migrations so legacy product schemas never fail on `SELECT`.
- **PostgreSQL Path (`not is_sqlite`, Code-Verified / Live PG `NOT TESTED`):** Inspects `insp.get_columns(tbl)` for legacy `FLOAT`/`DOUBLE`/`REAL` columns on all 6 monetary tables and runs in-place savepoint-guarded `ALTER TABLE ... ALTER COLUMN ... TYPE NUMERIC(12, 2) USING ROUND(COALESCE(..., 0)::numeric, 2)`.
- **SQLite Path (`is_sqlite`, Tested in CI/Pytest):** After committing additive columns, opens an isolated `AUTOCOMMIT` connection, sets `PRAGMA foreign_keys = OFF`, rebuilds any legacy `FLOAT` monetary table into `<tbl>__mig_new` (`NUMERIC(12, 2)`), copies all existing rows with `ROUND(CAST(col AS REAL), 2)` (`COALESCE(..., 0)` where `NOT NULL`), preserves `sqlite_sequence`, swaps via `DROP TABLE <tbl>` + `ALTER TABLE <tbl>__mig_new RENAME TO <tbl>` (without renaming parent table away first, keeping child FKs intact), recreates ORM indexes cleanly, and commits before re-enabling `PRAGMA foreign_keys = ON`.

### C. Honest Demo-Only Tax Presentation & Exact Frontend Totals
- Retained clearly simulated uniform `5%` GST & `₹15` promo (`> ₹50.00`) without fabricating HSN codes or legal GST slabs.
- Exposed `tax_mode = "DEMO_FLAT_5PCT_SIMULATED"` and `is_tax_invoice = False` on `OrderRead` ([schemas/order.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/order.py)), `AdminOrderVerificationDetail`, `AdminTransactionSummary` ([schemas/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/admin.py)), and `/admin/business-analytics` ([admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py)).
- Updated [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html):
  - Fixed odd-paisa CGST/SGST split using integer paise (`cGstPaise = Math.floor(taxesPaiseTotal / 2)`, `sGstPaise = taxesPaiseTotal - cGstPaise`, so `₹4.27` displays `₹2.13` + `₹2.14` = exact `₹4.27`).
  - Preserved server `item.total_price` on cart sync and used paise multiplication on line-item fallback.
  - Updated labels to `🧾 Demo Payment Receipt`, `Demo CGST Share (2.5%):`, `Demo SGST Share (2.5%):`, and `Demo Tax (5% Simulated)` alongside existing `"DEMO PAYMENT RECEIPT — NOT A REAL TAX INVOICE"`.

---

## 3. Verification & Remaining Limitations

- **Verified Tests ([test_stage10_1_defect_closure.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage10_1_defect_closure.py) & Chrome):**
  - Schema test verified `0` `Float` columns remain across all 11 ORM monetary columns.
  - Legacy SQLite historical DB test migrated `products` + `orders` (`FLOAT` -> `NUMERIC(12, 2)`) while preserving historical rows (`42.65`, `FS-HIST01`: `85.30`, `4.27`, `15.00`, `74.57`) and missing `description` column cleanly.
  - Discount threshold (`₹50.00 -> 0.0`, `₹50.01 -> 15.0`), CSV half-up (`42.655 -> 42.66`), concurrent checkouts matching `Order` + `Payment` amounts, refund + analytics consistency, and Chrome UI odd-paisa check (`oddPaisaGstSplitExact: true`, `demoReceiptTitleHonest: true`) all passed.
- **Remaining Limitations:** Live PostgreSQL `ALTER COLUMN TYPE NUMERIC(12,2)` execution is `NOT TESTED` locally (`psql`/`postgres` absent). Real-money GST billing remains out of scope until per-SKU HSN/GST rate metadata is supplied and approved by store finance.
