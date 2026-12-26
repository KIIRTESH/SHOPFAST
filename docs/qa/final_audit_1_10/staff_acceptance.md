# Staff POS Operations & Verification Acceptance (Stages 1–10)

---

## 1. Operational & Verification Controls Audited

| Staff Capability | Verified Behaviour & Evidence | Status |
|---|---|---|
| **Counter Isolation & RBAC** | Staff accounts (`role in {"admin", "staff"}`) bound to valid active `counter_number` via `validate_counter_access()`. Cross-counter order lookup, accept, scan, reset, discrepancy action, and `/staff/verify/complete` return `403 Forbidden` or counter-mismatch rejection (`test_counter_isolation.py`, Stage 10 `N4`). | **`PASS`** |
| **Order Acceptance & Anti-Takeover** | First accept marks `accepted_at`, `accepted_by_username`, moves staff/counter to `BUSY`; duplicate accept by same staff is idempotent (`200`); silent takeover by a second staff user is blocked (`409 Conflict`). Unpaid, cancelled, and refunded orders cannot enter queue (`test_stage4_staff_operations.py`). | **`PASS`** |
| **Duplicate Barcode Order Verification Fix (`BUG-IND-005`)** | Previously failed (`OVER_SCANNED`) when customer checked out two rows for the same product barcode; resolved cleanly in `orders.py` + `test_bug_ind_005_duplicate_barcodes_merge_and_no_wildcard_lookup`. | **`PASS`** |
| **Order Lookup Ambiguity Fix (`BUG-IND-005`)** | Replaced partial `.ilike("%...%")` matching with exact case-insensitive order / `FS-` lookup so strings like `"FS-"` cleanly return `404` instead of hijacking unrelated customer orders. | **`PASS`** |
| **Physical Scan, Discrepancy & Exit Clearance** | Handles unexpected items (`UNEXPECTED_ITEM`), over-scans (`OVER_SCANNED`), `SEND_TO_REGULAR_CHECKOUT` (`FLAGGED` + locks `Grant Exit Clearance`), `RESOLVE_AND_RESUME` (requires note >= 3 chars), blocks incomplete clearance (`400`) & duplicate clearance (`409`), and frees counter workload on completion. | **`PASS`** |
| **Staff Heartbeat & Availability** | `AVAILABLE`/`BUSY`/`BREAK`/`OFFLINE` + `POST /staff/heartbeat` enforced by `REQUIRE_EXPLICIT_STAFF_HEARTBEAT` & `STAFF_HEARTBEAT_TIMEOUT_SECONDS` (`orchestration_service.py`). **Operator requirement:** set `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true` in production host env vars. | **`PASS` (with host env set)** |
| **Camera Lifecycle & HID Scanner** | `stopStaffCamera()` runs on toggle off, `visibilitychange`, and `pagehide`; USB/Bluetooth HID keyboard buffer checks `150ms` inter-key timing (`NOT TESTED` on real HID wands locally). | **`PASS` (UI Lifecycle) / `NOT TESTED` (Hardware)** |
| **XSS Prevention in Queue, Scan & Receipts (`BUG-IND-003`)** | Escaped `customer_identifier`, `product_name`, `product_barcode`, `icon`, `order_number`, and `payment_reference` across `staff.html`. Verified in Chrome (`staffXssBlocked: true`). | **`PASS`** |
| **Responsive Layout (`768×1024`, `1366×768`, `1440×900`)** | Verified `0px` horizontal overflow across tablet/laptop/desktop widths (`final_audit_chrome_results.json`). | **`PASS`** |
