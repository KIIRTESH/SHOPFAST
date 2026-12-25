# Architecture & Workflow Audit (Stages 1–10)

---

## 1. System Topology (Single-Store, Single-Worker Authoritative Model)

SHOPFAST runs as a single-store monolithic FastAPI + SQLAlchemy Async application serving vanilla HTML/CSS/JS portals:
- **Customer Portal (`/shop` -> [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html)):** Guest/registered login, live product scan/search, backend-synced cart, demo payment sheet, Fast-Pass exit QR, and shopping history.
- **Staff Cashier Terminal (`/staff` -> [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html)):** Counter-isolated order queue, accept lock, physical barcode rescanning (USB/HID + camera + manual), discrepancy handling (`FLAGGED` / `RESOLVE_AND_RESUME`), and exit clearance.
- **Store Admin Console (`/admin` -> [frontend/admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html)):** Overview & real active queue (`AUD-006`), demo vs real volume analytics, product/inventory/CSV management, customer directory, shopping sessions/carts, counters, staff accounts, and manual orchestration recovery.
- **Process Model:** Single Uvicorn worker enforced via `_ensure_single_worker()` in [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) because [websocket_manager.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/websocket_manager.py) stores room subscriptions in process-local memory.

---

## 2. End-to-End Business Workflow Verification

```
Customer: Guest/Login -> GET /customer/sessions/current -> Cart CRUD (/carts/{id}/items)
   |
   v POST /orders (validates Product.is_active & price in DB, merges duplicate barcodes, deducts stock, sets PENDING reservation)
Demo Checkout: POST /orders/{order_number}/pay
   | (Conditional UPDATE -> SIMULATED_SUCCESS + Payment record)
   v assign_order_auto() (Backend selects best active/available counter under lock; customer override forbidden when ALLOW_COUNTER_OVERRIDE=False)
Staff Queue (/staff): POST /staff/orders/{order_number}/accept (idempotent per acceptor; 409 on takeover)
   |
   v POST /staff/verify/scan (matches expected OrderItem qty; flags UNEXPECTED_ITEM / OVER_SCANNED)
   +--> Matched all items -> POST /staff/verify/complete -> verification_status = CLEARED, decrements counter workload
   +--> Discrepancy -> POST /staff/verify/discrepancy -> FLAGGED or RESOLVE_AND_RESUME (with >=3 char note)
   |
Admin Oversight (/admin): Live WS + REST monitor, manual reassign, adjust-stock, reconcile, atomic REFUND (restores stock once)
```

---

## 3. Core Invariants Audited

| Architectural Guarantee | Verified Code Locus | Status |
|---|---|---|
| **Single-Store Boundary** | No multi-store/tenant table exists; single store counter pool (`01`–`07`, etc.) managed directly. | **`PASS`** |
| **Backend Authority (Price, Stock, Counter)** | Customer `unit_price`, total fields, and `preferred_counter` are ignored when `ALLOW_COUNTER_OVERRIDE=False` (enforced non-overridable in `ENVIRONMENT=production` in [config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py)). | **`PASS`** |
| **Payment vs Verification Separation** | Paid orders (`SIMULATED_SUCCESS`) remain `verification_status="PENDING"` until staff physically clears (`CLEARED`) or flags (`FLAGGED`). Payment references use `DEMO-...` (`PAYMENT_MODE_DEMO`). | **`PASS`** |
| **Counter Isolation & Admin RBAC** | `validate_counter_access()` restricts counter staff to their assigned counter; `require_store_admin()` gates store-wide analytics, catalog, CSV, staff, and customer directory endpoints. | **`PASS`** |
| **Offline LAN vs Disconnected Client Boundary** | Local `html5-qrcode.min.js` (`hasHtml5QrcodeLocal: true`) and server PNG QR (`/qr-image`) work offline from public CDN; server connectivity remains required for catalog lookup, stock locks, and demo payment. | **`PASS`** |
