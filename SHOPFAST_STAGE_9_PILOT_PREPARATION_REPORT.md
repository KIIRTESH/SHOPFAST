# SHOPFAST — Stage 9 Report: Controlled Supermarket Pilot Preparation

> **Date:** 2026-12-25  
> **Branch:** `feat/counter-authority-sync` (base `a4dd90a`, tracking `origin-ssh/main`)  
> **Baseline Reviewed:** [SHOPFAST_STAGE_8_PRODUCTION_READINESS_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_8_PRODUCTION_READINESS_REPORT.md) (**`171 passed`** backend pytest suite; headless Chromium `161.0.8219.4` 3-role acceptance passed; Gate: `CONDITIONAL PASS`)  
> **Git actions taken:** None. **No commit, push, merge, deploy, live pilot start, data deletion, or Stage 10 work performed.**

---

## Final Pilot Readiness Decision

**`CONDITIONALLY READY`**

- **Baseline verification:** Zero code-level P0/P1 defects remain unresolved in Stage 8 (`S7-PAY-001`, `S7-INV-001`, `S8-PG-001`, `S8-PG-002`, `S8-OFFLINE-001`, and `S8-SEC-001` are implemented and verified in code/tests). Open Stage 8 items are bounded deployment constraints (`S8-WS-MW`: stay single-worker for in-memory WebSockets) and pre-pilot operational prerequisites (`PostgreSQL` staging run, automated backups, and physical hardware testing).
- **Why `CONDITIONALLY READY` (not `READY FOR SUPERVISED PILOT`):** Staging **PostgreSQL**, scheduled **backups**, physical **iPhone Safari / Android Chrome / Samsung Internet / USB & Bluetooth barcode-wand** checks, and owner sign-off/deployment remain outstanding prerequisites.

---

## 1. Stage 9 Pilot Deliverables Created

1. [SHOPFAST_STAGE_9_PILOT_PREPARATION_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_9_PILOT_PREPARATION_REPORT.md) (this report)
2. [docs/pilot/store_setup_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/store_setup_checklist.md)
3. [docs/pilot/staff_operating_procedure.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/staff_operating_procedure.md)
4. [docs/pilot/customer_quick_guide.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/customer_quick_guide.md)
5. [docs/pilot/device_acceptance_matrix.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/device_acceptance_matrix.md)
6. [docs/pilot/failure_recovery_procedures.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/failure_recovery_procedures.md)
7. [docs/pilot/privacy_and_data_handling.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/privacy_and_data_handling.md)
8. [docs/pilot/pilot_success_metrics.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/pilot_success_metrics.md)
9. [docs/pilot/go_no_go_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/go_no_go_checklist.md)

---

## 2. 12-Step Store Workflow Validation (Procedure vs Software vs Config)

| Step | Store Workflow Step | Human / Store Procedure | Software Mechanism Already Built | Required Configuration Setting |
|---|---|---|---|---|
| **1** | Admin prepares products, prices, available stock | Curate 15–25 packaged SKUs with verified shelf prices & physical counts; deactivate unused SKUs; reconcile before opening. | `/admin` `tab-catalog`, `Add/Edit Product`, `Adjust Stock`, `Reconcile` (`409` if reserved), CSV import/export, immutable `product_price_history`. | `LOW_STOCK_THRESHOLD=10` |
| **2** | Staff log in & become available at counters | Cashiers sign into `/staff` with named credentials and select `Status: AVAILABLE` (`#staffAvailabilitySelect`); toggle unused lanes `OFFLINE`/`MAINTENANCE`. | `validate_counter_access()`, counter isolation (`403`), staff heartbeat ping (`POST /staff/heartbeat`), WS `/ws/counter/{n}`. | `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`, `STAFF_HEARTBEAT_TIMEOUT_SECONDS=180` |
| **3** | Customer opens SHOPFAST & starts session | Customer scans aisle poster URL (`/shop`) and taps `Continue as Guest` or signs in/up. | Isolated guest account (`/auth/guest`), `shopping_sessions` lifecycle (`ACTIVE`), safe guest linking (`/auth/register` or `/customer/link-guest`). | `SHOPPING_SESSION_EXPIRE_MINUTES=120`, `ENVIRONMENT=production`, `ALLOW_DEFAULT_CREDENTIALS=false` |
| **4** | Customer scans products & builds cart | Scan barcode (`Start Scanning`), type manual digits, or `Search` catalog (`#catalogSearchInput`); edit `+`/`-`/remove in Cart. | Bundled local `/static/vendor/html5-qrcode.min.js`, 12/13-digit lookup fallback, duplicate debounce, concurrency-safe `/carts/{id}/items`, multi-tab `rehydrateCart()`. | `Permissions-Policy: camera=*`, HTTPS enabled on host |
| **5** | Backend validates prices & stock | Customer verifies server-computed subtotal, 5% GST tax, promo rules against shelf tag before checkout. | `orders.py` ignores client prices/counters, atomically checks & decrements `Product.stock_qty >= qty`, creates immutable `OrderItem.unit_price`. | `STOCK_RESERVATION_MINUTES=15` |
| **6** | Customer completes simulated Demo Payment | Customer reviews **Demo Payment (`Simulation only. No actual money will be transferred.`)** and taps Pay Now once. | `POST /orders/{n}/pay` idempotency guard, atomic conditional `UPDATE`, `DEMO-...` ref (`SIMULATED_SUCCESS`), `SALE_FINALIZED` zero-delta ledger row. | Demo mode mandatory (no external payment gateway) |
| **7** | Backend assigns eligible counter | Customer follows Fast-Pass counter number rather than picking any counter manually. | `orchestration_service.select_best_counter()` scores `ACTIVE` + `AVAILABLE` lanes with capacity & Express bias, logs `OrderAssignmentLog`. | `ALLOW_COUNTER_OVERRIDE=false` (enforced in prod), counter capacity e.g. `5` |
| **8** | Staff accepts order & physically rescans | Cashier taps `Accept` → `Open` in `/staff`, checks Fast-Pass `#FS-XXXXXX`, scans physical units with USB/Bluetooth wand or camera. | Anti-takeover ownership lock (`409`), idempotent accept (`200`), sequential scan verification (`verified_quantity`). | `ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS=300` |
| **9** | SHOPFAST detects missing/extra/mismatched items | Cashier halts bagging on red `⚠️ ITEM NOT IN PAID CART` buzzer/card and verifies basket contents with customer. | Unknown/excess barcode triggers `FLAGGED` discrepancy state and locks `✓ Grant Exit Clearance` button. | Enabled by default in verification engine |
| **10** | Staff resolves discrepancy & completes verification | Cashier taps `Remove Item & Continue` (extra returned) or `Escalate to Supervisor`, then `✓ Resolve Flag & Resume` and `✓ Grant Exit Clearance`. | `staff_audit_logs` records actor, timestamp, notes; duplicate completion blocked (`409`); counter capacity updates cleanly. | Server-computed timestamps (spoofed durations ignored) |
| **11** | Customer sees final order status | Customer shows green `CLEARED` Fast-Pass / Digital Receipt at exit without reloading manually (or refreshes cleanly). | `ws/order/{n}` pushes `ORDER_CLEARED` / `ORDER_FLAGGED`; polling/rehydrate fallback recovers state on reload. | Single Uvicorn worker (`ws_mode: in_memory_single_worker`) |
| **12** | Admin sees orders, staff, counters & stock ledger | Admin monitors `/admin` (`Overview`, `Transactions`, `Counters`, `Catalog`, `Analytics`) and closes out shelf reconciliation. | `AUD-006` active queue, `Physical`/`Reserved`/`Available` stock, append-only movement + price history, separation of Demo totals from ₹0.00 real revenue. | Scheduled managed PostgreSQL snapshots configured |

---

## 3. Pilot Configuration Summary (`SHOPFAST-STORE-01`)

- **Store scope:** Single store (`SHOPFAST-STORE-01`), single Uvicorn worker with single shared managed PostgreSQL DB.
- **Accounts:** `1` Store Admin (`INITIAL_ADMIN_USERNAME` + strong credential via env), `2–3` named staff accounts created via `/admin` (`tab-staff`, zero default `1234` PINs), `0` shared pilot guest accounts (`/auth/guest` creates isolated per-trip users).
- **Counters:** `2–3` active lanes (`Counter 01` Standard, `Counter 03` Express `<= 5 items`, optional `Counter 02` Standard, max active capacity `5` each); unused lanes set to `OFFLINE`/`MAINTENANCE`.
- **Lifecycle timers:** Session expiry `120` min; unpaid reservation expiry `15` min (released once by maintenance loop / `Run Recovery`); unaccepted assignment recovery threshold `300` s; explicit staff heartbeat timeout `180` s (`REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`).
- **Controlled catalogue:** `15–25` physical packaged SKUs with verified GS1 check digits (`BUG-015` seed audit plan respected — new/pilot SKUs verified cleanly).

---

## 4. Technical Blockers, Store Dependencies & Outstanding Manual Tests

### Technical Blockers (Must Clear Before Pilot Opens)
1. **Live PostgreSQL staging verification (`NOT TESTED` locally):** Confirm empty + repeat `init_db()`, `171` pytest suite, concurrent reservation/refund/reconcile contention, and `uq_users_active_registered_email_lower` / `uq_inventory_audit_idempotency_key` on real PG (`postgresql_verification.md`).
2. **Automated PostgreSQL backups (`NOT CONFIGURED`):** Enable provider snapshots/PITR + verified pre-pilot `pg_dump` restore (`backup_recovery_plan.md`).
3. **Single-worker constraint (`S8-WS-MW`):** Pilot **must** run 1 Uvicorn worker unless Redis Pub/Sub is added; Render free tier (`$0`) sleeps after idle periods unless kept awake during pilot hours or upgraded.

### Store Dependencies
1. **Provisioning real store environment:** Enter `DATABASE_URL`, `INITIAL_ADMIN_USERNAME`, `INITIAL_ADMIN_PIN`, `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`, `ENVIRONMENT=production` on host; approve commit & deploy.
2. **Store physical prep:** Curated physical SKU tags matching backend prices/stock, printed **"Demo / Simulation Payment Pilot"** signage at aisles & counters, reliable aisle + counter Wi-Fi, charged cashier tablets + paired USB/Bluetooth wands.
3. **Cashier & floor briefing:** Train pilot staff on `Accept` → scan → `Remove` / `Escalate` → `Resolve Flag & Resume` → `Grant Exit Clearance` and `BREAK`/`OFFLINE` status changes.

### Manual Physical-Device Tests Still Outstanding (`NOT TESTED` in Container)
Complete all rows in [device_acceptance_matrix.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/device_acceptance_matrix.md):
- Physical **iPhone Safari** (`?scandebug=1` & `?decoder=wasm`) & **iPhone Home-Screen PWA**.
- Physical **Android Chrome**, **Samsung Internet**, and **Android PWA**.
- Physical **USB & Bluetooth HID barcode wands** (`150ms` inter-key timer check in `/staff`).
- **Real supermarket lighting** (glare/dim corners), **weak Wi-Fi / Airplane-mode recovery**, and **scripted discrepancy drills** on physical counters.
