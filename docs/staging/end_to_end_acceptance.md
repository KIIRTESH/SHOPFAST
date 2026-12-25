# Stage 10 End-to-End Staging & Stress Acceptance Results

**Executed Script:** [scanner-bench/stage10_staging_acceptance.js](file:///home/kiirtesh/SHOPFAST/shopfast/scanner-bench/stage10_staging_acceptance.js)  
**Output Artifact:** [docs/staging/evidence/stage10_acceptance_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/staging/evidence/stage10_acceptance_results.json)  
**Browser:** Headless Chromium `161.0.8219.4` (Isolated port `8032`, fresh `/tmp/shopfast_s10_e2e.db`, single Uvicorn worker)

---

## 1. 16-Step Full Customer -> Staff -> Admin Flow

| Flow Segment | Verified Result | Classification |
|---|---|---|
| **1–2. Admin Setup & SKU Preparation** | Admin signed into `/admin` (`1440×900`), created `S10PILOT` (`₹60.00`, `stock=5`) & `S10SCARCE` (`₹100.00`, `stock=1`) (`adminPreparedProducts: true`). | **`PASS`** |
| **3–8. Customer Mobile Shopping (`390×844`) & Demo Payment** | Opened `/shop`, started isolated Guest session, scanned `S10PILOT` (x2) + `8901719128608` Parle-G (x1), reviewed server calculation `₹137.25` (`145 + 7.25 - 15.00`), paid via **Demo Payment (`DEMO`, `SIMULATED_SUCCESS`)** on `#FS-CC2192`, received backend-assigned Counter **`03`**. | **`PASS`** |
| **9–14. Staff Verification, Discrepancy & Clearance (`1366×768`)** | Counter `03` staff became `AVAILABLE`, accepted & opened `#FS-CC2192`, scanned unexpected item `8901063029255` -> triggered red discrepancy -> escalated -> resolved via `RESOLVE_AND_RESUME`, scanned physical items (`3/3`), and clicked `Grant Exit Clearance` ([01_s10_staff_cleared.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/staging/evidence/01_s10_staff_cleared.png)). | **`PASS`** |
| **15. Customer Live Receipt Sync** | Customer mobile `390×844` received `CLEARED` status for `#FS-CC2192` (`customerSawCleared: true`, `₹137.25`) ([02_s10_customer_cleared_390.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/staging/evidence/02_s10_customer_cleared_390.png)). *(Visual note: red `#offlineBanner` shown in screenshot because loopback-only Linux container exposes `navigator.onLine === false` to Chromium; verified via `customerOnlineState`.)* | **`PASS`** |
| **16. Admin Dashboard Reconciliation** | Admin Overview showed `VERIFIED TODAY: 1`, `DEMO PAYMENT VOLUME: ₹137.25` (`Simulated only — Real payments: ₹0.00`), `Counter 03: ₹137.25`, zero stale queue backlog ([03_s10_admin_overview.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/staging/evidence/03_s10_admin_overview.png)). | **`PASS`** |

---

## 2. Negative, Concurrency & Failure-Recovery Scenarios

| Scenario | Verified Behavior | Result |
|---|---|---|
| **N1. Competing last-unit stock (`stock_qty=1`)** | 2 simultaneous `Promise.all` guest orders on `S10SCARCE`: exactly `1` won (`201`), `1` blocked (`400`), stock never negative (`competingStock1Winner1Blocked: true`). | **`PASS`** |
| **N2. Duplicate Pay Now idempotency & double-pay** | First `/pay` -> `200`; replay with same key `s10_dup_pay` -> `200` returning identical `payment_reference`; second attempt with new key `s10_dup_pay_2` -> `409 Conflict` (`duplicatePayHandled: true`). | **`PASS`** |
| **N3. All counters unavailable -> UNASSIGNED -> Recovery** | Paused all 5 counters (`200` x5) -> paid order safely stored as `assigned_counter_number: "UNASSIGNED"` -> set Counter `01` `ACTIVE` -> auto-recovered cleanly to `"01"` (`afterCounter: "01"`, `unassignedPaidOrderRecovered: true`). | **`PASS`** |
| **N4. Staff Break Persistence & RBAC Boundaries** | Staff `BREAK` status persisted (`staffBreakPersisted: true`); anonymous `/admin/analytics` -> `401`; customer -> `/admin/analytics` & `/staff/dashboard` -> `403`; `staff02` accepting Counter `01` order -> `403`. | **`PASS`** |
| **N5. Disconnect / Page Reload Recovery** | Closed Customer & Admin WebSockets and reloaded both pages; both restored full post-clear order/analytics state with zero errors. | **`PASS`** |
| **Logs & Token Security** | `logs.pageErrors: []`, `securityLogCheck.rawTokenLeakedInServerLog: false`. | **`PASS`** |
