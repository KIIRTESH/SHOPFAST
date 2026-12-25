# SHOPFAST — Stage 9 Data Handling & Privacy Policy (Controlled Pilot)

---

## 1. Data Collected During Pilot

| Role / Trip Type | Fields Stored in PostgreSQL | Avoided / Prohibited Collection |
|---|---|---|
| **Guest Shopper (`/auth/guest`)** | Generated `username` (`guest_<hex>`), `display_name` (`Guest Shopper`), `is_guest=True`, `shopping_sessions` code & timestamps, cart items, demo orders. | **No** name, email, phone, payment card, UPI VPA, Aadhaar/ID, or precise GPS stored for guests. |
| **Registered Shopper (`/auth/register`)** | `username`, `display_name`, optional `email` & `phone`, salted PBKDF2-HMAC-SHA256 `pin_hash` / `pin_salt` (`200,000` rounds), active cart, demo orders, payment simulation references (`DEMO-...`). | **No** real card numbers, CVV, bank credentials, or plaintext PINs ever stored. |
| **Staff Cashier** | `username`, `display_name`, hashed PIN, `role`, `counter_number`, `availability_status`, `last_seen_at`, `staff_audit_logs` (accept/scan/flag/complete actions). | No customer PII outside assigned counter operational view. |
| **Store Admin** | Same account schema (`role=store_admin`), audit actor username on inventory/reconciliation/refund actions. | No raw tokens/hashes returned by any API endpoint. |

## 2. Role-Based Visibility Matrix

| Data Element | Customer | Assigned Counter Staff | Unassigned Staff | Store Admin |
|---|---|---|---|---|
| Own active cart, Fast-Pass, order history | Yes | N/A | N/A | Store-wide read |
| Other customer's cart / order / email / phone | **Blocked (`403`)** | **Hidden** (sees only assigned order customer `display_name` + items + verification status) | **Blocked (`403`)** | Customer directory & order timelines |
| Counter revenue & business analytics | **Masked (`0.0` / `403`)** | Own counter revenue only | **Blocked (`403`)** | Full analytics (`DEMO` clearly separated from ₹0 real) |
| Inventory cost/adjustments/CSV export | **Blocked (`403`)** | **Blocked (`403`)** | **Blocked (`403`)** | Full ledger (no secrets exported) |

## 3. Session & Audit Log Retention

- **Auth Sessions (`user_sessions`):** Expire after **7 days** (`SESSION_EXPIRE_HOURS = 168`); deleted immediately on `/auth/logout` or username/password change.
- **Shopping Sessions (`shopping_sessions`):** Auto-expire after **120 minutes** (`SHOPPING_SESSION_EXPIRE_MINUTES`) if not completed.
- **Audit Logs (`inventory_audit_logs`, `product_price_history`, `order_assignment_logs`, `staff_audit_logs`):** Append-only during the pilot to preserve traceability across stock, prices, assignments, and discrepancies.

## 4. Test-Data Hygiene & Separation From Real Store Operations

1. **Dedicated Pilot Database:** Never connect test scripts (`pytest`, `stage*_chrome_demo.js`) or personal developer machines to the live pilot `DATABASE_URL`.
2. **Pre-Pilot Cleanliness:** Run the pilot against a freshly initialized staging/pilot PostgreSQL database seeded **only** with pilot counters, curated pilot SKUs, and named non-default staff/admin accounts (`ALLOW_DEFAULT_CREDENTIALS=false`).
3. **Consent & Retention Closeout:** Display clear tabletop signage that pilot activity records synthetic demo orders; export anonymized metrics after pilot review and wipe/archive test shopper accounts per store policy.
4. **No Tokens in Logs:** `_TokenRedactionFilter` scrubs `?token=` query strings from Uvicorn logs; screenshots and reports must never include `Authorization` headers or `SHOPFAST_*_TOKEN` values.
