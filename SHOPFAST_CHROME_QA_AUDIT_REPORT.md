# SHOPFAST — Chrome QA, Customer Experience, Bug Hunt & Live Demonstration Report

> **Audit date:** 2026-12-24  
> **Scope:** Read-only testing and live Chrome demonstration. **No bugs were fixed during this audit**, no UI/UX was redesigned, no real payments were executed, and nothing was committed, pushed, merged, or deployed.  
> **Honesty note:** All browser tests ran in **headless Chromium 161.0.8219.4** (desktop + mobile viewport emulation) on desktop Linux. Physical **iPhone Safari**, **physical Android Chrome/Samsung Internet**, and **installed mobile PWAs** were **not** tested here and require physical-device verification using [mobile-scanner-verification.md](docs/mobile-scanner-verification.md).

---

## Section A: Executive Summary

- **Overall condition:** The **core single-customer → counter → staff → admin flow genuinely works end-to-end**, with clean UI/UX, 0px horizontal overflow across all 5 tested viewports, strong RBAC/IDOR/WebSocket authorization, and `118 passed` automated tests.
- **What genuinely works:** Registration, unique guest sessions, login/logout, camera barcode scanning (live preview preserved, sliding debounce `A → B → A` exact), manual barcode entry, server-authoritative cart pricing/stock, checkout idempotency, backend-controlled counter assignment (`preferred_counter` ignored by default, concurrent checkouts spread evenly across counters), staff physical-item verification with discrepancy detection, live order status propagation to Customer History and Admin Transactions, refunds restoring stock and blocking subsequent scans/completions, and 0 foreign-key integrity errors.
- **What is broken (confirmed bugs):**
  - **P1:** Concurrent `POST /api/v1/carts/{id}/items` lost **8 of 10** updates on SQLite (`actual_qty: 2` vs `10`, all returning `200 OK`) and wedged the SQLite backend for >41s on a fresh cart (`BUG-001`).
  - **P1:** Missing `/api/v1/ws/cart/{cart_id}` WebSocket endpoint — `carts.py` broadcasts `CART_UPDATED` to `cart:{id}`, but clients are rejected with HTTP `403` (`BUG-002`).
  - **P2:** Negative/zero cart quantities coerced to `+1` returning `200 OK` (`BUG-003`), zero product price accepted (`201`, `BUG-004`), nonexistent `cart_id` accepted on checkout (`201`, `BUG-008`), revenue KPIs include unverified `PENDING` orders (`BUG-007`), `#scannerFeedbackText` stayed empty after unknown barcode `0000000000000` (`BUG-006`), WS session tokens appear in Uvicorn access logs (`BUG-010`).
  - **P3:** Minor UI/format issues (`BUG-011` toast overlap on mobile scan header, `BUG-012` clipped placeholder & `"Payment ₹0 PAID ✓"` idle header pill on `/staff`, `BUG-013` `"1 Items"` grammar, `BUG-014` `UPC-E` unsupported in `html5-qrcode@2.3.8` JS decoder, `BUG-015` two invalid GS1 check-digit barcodes in `init_db.py`, `BUG-016` harmless rapid-toggle `AbortError` inside `html5-qrcode@2.3.8`).
- **What is not implemented:** Customer Directory (`/api/v1/admin/customers` → `404`), Shopping Sessions Admin View (`/api/v1/admin/sessions` → `404`), Staff Active Unsubmitted Carts (`/api/v1/staff/carts` → `404`), Customer `My Account` screen, guest-to-account linking, `ABANDONED` cart lifecycle job, and multi-store `Store` table.
- **Ready for a real supermarket pilot?** **Not yet.** Fix **BUG-001** (concurrent cart race/SQLite lock), **BUG-002** (authorized cart WS), **BUG-003/BUG-004** (input validation), and verify on real iPhone + Android hardware against PostgreSQL (Neon) first.

---

## Section B: Environment & Test Setup

- **Branch & commit:** `feat/counter-authority-sync` (branched from `origin-ssh/main` `a4dd90a`, includes Stage 1 uncommitted counter-authority/concurrency changes).
- **Browser:** Headless Chromium **`161.0.8219.4`** (via Playwright). Desktop + mobile viewport emulation (`--use-fake-device-for-media-stream --use-fake-ui-for-media-stream --use-file-for-fake-video-capture=scanner-bench/video/fake_cam.y4m`).
- **Environment:** `ENVIRONMENT=development` (isolated temporary SQLite DBs `/tmp/shopfast_chrome_qa.db` and `/tmp/shopfast_backend_qa.db`; project `fastshop.db` was **never** modified or deleted).
- **URLs:** Chrome QA server `http://127.0.0.1:8020` | Backend QA server `http://127.0.0.1:8021`.
- **Test accounts used (no credentials exposed):** newly registered disposable customers (`qa_demo_*`, `qa_c1_*`, `qa_c2_*`), two disposable guest accounts, seeded dev-only staff accounts (`staff01`, `staff03`), and seeded dev-only store admin (`admin`).
- **Database tables verified:** `cart_items`, `carts`, `counters`, `order_items`, `orders`, `products`, `queue_tickets`, `user_sessions`, `users` (`PRAGMA foreign_key_check` = `[]`).
- **Health check:** `{"status":"healthy","database":"connected","service":"FASTSHOP API","version":"2.0.0","environment":"development"}`.
- **Console / page errors during Chrome QA:** `0` uncaught `pageErrors`; the only `2` console errors / failed requests were intentional negative tests (`404` on unknown barcode `0000000000000` and `401` on wrong staff PIN).
- **Evidence folder:** [docs/qa/chrome-audit/](docs/qa/chrome-audit/) (tokens in `backend_qa_stderr.log` were redacted).

---

## Section C: Customer Experience Results

| Step | Result | Evidence |
|---|---|---|
| Landing page (`/`) desktop `1440×900` & mobile `390×844` | **PASS** — `0px` overflow, 7 links to `/shop` | [01_landing_desktop_1440.png](docs/qa/chrome-audit/customer/01_landing_desktop_1440.png), [02_landing_mobile_390.png](docs/qa/chrome-audit/customer/02_landing_mobile_390.png) |
| Empty login validation | **PASS** — `"Please enter your username and PIN."` | [03_auth_login_mobile.png](docs/qa/chrome-audit/customer/03_auth_login_mobile.png) |
| Register new customer / empty register / duplicate / wrong PIN | **PASS** — `201` / `422` / `409` / `401` | `backend_qa_results.json` |
| Unique guest sessions & blocking guest `change-pin` | **PASS** — distinct `user_id`, `403` on `change-pin` | `backend_qa_results.json` |
| Customer UI isolation (no Staff/Admin login buttons) | **PASS** — `noStaffOrAdminLeak: true` | [01_customer_home.png](docs/qa/chrome-audit/end-to-end/01_customer_home.png) |
| Fake-camera scanning (A → blank → B) & live preview kept | **PASS** — `videoCount: 1`, server prices `₹56`, `₹35` | [02_customer_scan_live.png](docs/qa/chrome-audit/end-to-end/02_customer_scan_live.png) |
| Manual valid barcode entry (`8901719128608`) | **PASS** — added `Parle-G Royale` | `chrome_qa_results.json` |
| Manual unknown barcode (`0000000000000`) | **PARTIAL** — API returned `404`, but `#scannerFeedbackText` read empty in automated check (`BUG-006`) | `chrome_qa_results.json` |
| Camera stopped on leaving Scan screen | **PASS** — `videosAfterLeavingScanner: 0` | `chrome_qa_results.json` |
| Cart qty `+1`, delete item, page reload persistence | **PASS** — reloaded exact items (`Maggi ×2`, `Notebook ×3`) & server totals (`₹217.00 - ₹15.00 + ₹10.85 = ₹212.85`) | [03_customer_cart_before_reload.png](docs/qa/chrome-audit/end-to-end/03_customer_cart_before_reload.png), [04_cart_after_reload.png](docs/qa/chrome-audit/customer/04_cart_after_reload.png) |
| Demo Payment sheet clearly labeled | **PASS** — `"DEMO PAYMENT — Real payments are disabled. No money is charged."` | [04_customer_demo_payment.png](docs/qa/chrome-audit/end-to-end/04_customer_demo_payment.png) |
| Order confirmation / Fast-Pass | **PASS** — `#FS-70A862`, assigned Counter `03`, `₹212.85` | [05_customer_fastpass.png](docs/qa/chrome-audit/end-to-end/05_customer_fastpass.png) |
| Order history updated to `CLEARED` after staff verification | **PASS** — `#FS-70A862` `✓ Cleared` | [09_customer_history_cleared.png](docs/qa/chrome-audit/end-to-end/09_customer_history_cleared.png) |
| Customer `My Account` profile screen | **NOT IMPLEMENTED** | Source inspection |

- **UX observations (no changes made):** On `390×844` scan view, the floating toast overlaps the top `Scan Barcode` header (`BUG-011`); cart bar shows `"1 Items"` instead of `"1 Item"` (`BUG-013`).

---

## Section D: Staff Experience Results

- Wrong staff password rejected (`401`, `"Invalid username or password."`): **PASS**.
- `staff03` login & live queue showed `#FS-70A862` (`5 items · ₹212.85`): **PASS** ([06_staff_queue.png](docs/qa/chrome-audit/end-to-end/06_staff_queue.png)).
- Verification flow via staff API (`lookup` → `UNEXPECTED_ITEM` on `8901719128608` → `MATCHED` ×5 → `ALL_CLEARED` → `complete` `CLEARED`): **PASS** ([08_staff_verified.png](docs/qa/chrome-audit/end-to-end/08_staff_verified.png)).
- Staff dashboard & transactions tabs: **PASS** ([01_staff_dashboard.png](docs/qa/chrome-audit/staff/01_staff_dashboard.png), [02_staff_transactions.png](docs/qa/chrome-audit/staff/02_staff_transactions.png)).
- Cross-counter isolation (`staff01` looking up Counter `03` order): **PASS** (`400`).
- Cross-counter WS (`staff01` → `/ws/counter/03`): **PASS** (`403`).
- Active unsubmitted customer carts for staff (`/api/v1/staff/carts`): **NOT IMPLEMENTED** (`404`).
- Minor UI glitches observed: idle header displays `"Payment ₹0 PAID ✓"` with no order selected, and manual input placeholder clips as `"Scan barcode or enter Sh"` (`BUG-012`).

---

## Section E: Admin Experience Results

- Admin login (`store_admin`), overview KPIs, 5-counter live status table, live transactions stream: **PASS** ([07_admin_overview.png](docs/qa/chrome-audit/end-to-end/07_admin_overview.png)).
- Admin Transactions tab showed `#FS-70A862` as `CLEARED`: **PASS** ([10_admin_transactions.png](docs/qa/chrome-audit/end-to-end/10_admin_transactions.png)).
- Catalog, Counters, and Staff tabs rendered cleanly: **PASS** ([01_admin_catalog.png](docs/qa/chrome-audit/admin/01_admin_catalog.png), [02_admin_counters.png](docs/qa/chrome-audit/admin/02_admin_counters.png), [03_admin_staff.png](docs/qa/chrome-audit/admin/03_admin_staff.png)).
- Product validation: negative price rejected (`422`), duplicate barcode rejected (`400`), **zero price accepted (`201`, `BUG-004`)**.
- Refund lifecycle: `refund` returned `200`, then `scan`/`complete`/`reset` after refund all rejected (`400`).
- Analytics DB reconciliation: `total_revenue` (`972.3`) matched `SUM(total_amount)` for all `PAID` non-cancelled orders **including 10 unverified `PENDING` orders** (`db_cleared_sum_only: 0`, `BUG-007`).
- Customer Directory (`/api/v1/admin/customers`) & Shopping Sessions (`/api/v1/admin/sessions`): **NOT IMPLEMENTED** (`404`).

---

## Section F: End-to-End 3-Role Demonstration Results

Executed live across **3 simultaneous Chrome contexts** (Customer `390×844` + `staff03` `1366×768` + `admin` `1440×900`):

1. Customer entered `/` → `/shop`, registered `qa_demo_222641`: **PASS** ([01_customer_home.png](docs/qa/chrome-audit/end-to-end/01_customer_home.png)).
2. Scanned `8901058003765` (Maggi) and `8902519009807` (Classmate Notebook) via fake camera; live video remained visible (`videoCount: 1`): **PASS** ([02_customer_scan_live.png](docs/qa/chrome-audit/end-to-end/02_customer_scan_live.png)).
3. Added `8901719128608` (Parle-G) manually, changed Maggi qty `+1`, removed Parle-G, reloaded page → cart persisted (`Maggi ×2`, `Notebook ×3`, `₹212.85`): **PASS** ([03_customer_cart_before_reload.png](docs/qa/chrome-audit/end-to-end/03_customer_cart_before_reload.png)).
4. Completed Demo Payment checkout → order **`#FS-70A862`** assigned to Express Counter **`03`**: **PASS** ([04_customer_demo_payment.png](docs/qa/chrome-audit/end-to-end/04_customer_demo_payment.png), [05_customer_fastpass.png](docs/qa/chrome-audit/end-to-end/05_customer_fastpass.png)).
5. `staff03` logged in, saw `#FS-70A862` in live queue, triggered `UNEXPECTED_ITEM` discrepancy with `8901719128608`, scanned all 5 expected items (`ALL_CLEARED`), completed verification (`CLEARED`): **PASS** ([06_staff_queue.png](docs/qa/chrome-audit/end-to-end/06_staff_queue.png), [08_staff_verified.png](docs/qa/chrome-audit/end-to-end/08_staff_verified.png)). *(Note: item scanning step executed via authenticated `fetch` inside the logged-in `staff03` browser session.)*
6. Customer History updated to `✓ Cleared`: **PASS** ([09_customer_history_cleared.png](docs/qa/chrome-audit/end-to-end/09_customer_history_cleared.png)).
7. Admin Overview & Transactions reflected `#FS-70A862` `CLEARED` (`₹212.85`): **PASS** ([07_admin_overview.png](docs/qa/chrome-audit/end-to-end/07_admin_overview.png), [10_admin_transactions.png](docs/qa/chrome-audit/end-to-end/10_admin_transactions.png)).

---

## Section G: Backend & Database Validation (7 Risk Areas)

1. **`preferred_counter` override:** **FIXED (on `feat/counter-authority-sync`)** — ignored by default (`requested "04"`, assigned `"03"`).
2. **Cancelled/refunded orders in active counter load:** **FIXED (on `feat/counter-authority-sync`)** — covered by `test_cancelled_and_refunded_orders_do_not_inflate_counter_load`.
3. **Simultaneous checkouts counter assignment:** **PASS** — 6 concurrent large orders distributed evenly `{"04": 2, "01": 2, "02": 2}`, `0` errors. *(PostgreSQL `pg_advisory_xact_lock` path not tested against real Postgres.)*
4. **Authorized cart WebSocket channel:** **FAIL (`BUG-002`)** — `/api/v1/ws/cart/{id}` returned HTTP `403`.
5. **Concurrent cart item updates:** **FAIL (`BUG-001`)** — first run hit `ReadTimeout` (>41s server stall on SQLite); second run returned 10× `200 OK` with **`actual_qty: 2` instead of `10`** (8 lost updates).
6. **Cart lifecycle states:** **PARTIAL (`BUG-008`)** — checkout with `cart_id` marks `COMPLETED` and empties items, but nonexistent `cart_id` silently returns `201` and idle carts remain `ACTIVE` forever (no `ABANDONED` transition).
7. **Order & cart ownership:** **PASS** — cross-user cart (`403`), order (`403`), customer order (`403`), QR (`403`), cross-user idempotency (`409`).
- **Fake client price ignored:** **PASS** (sent `0.01`, billed `25.00` + `1.25` GST = `26.25`).
- **Foreign keys:** `PRAGMA foreign_key_check` returned `[]`.

---

## Section H: Security & Authorization Results

| Negative Test | Status | Result |
|---|---|---|
| Unauthenticated `/customer/orders`, `/carts/*`, `/staff/dashboard`, `/admin/analytics`, `POST /orders` | `401` | **PASS** |
| Invalid Bearer token | `401` | **PASS** |
| Customer → Staff API / Admin API / Staff login portal | `403` | **PASS** |
| Staff → Admin API / Admin login portal / `POST /products` | `403` | **PASS** |
| Guest → `POST /auth/change-pin` | `403` | **PASS** |
| Customer 2 → Customer 1 cart / order / QR / order WS / idempotency key | `403` / `409` | **PASS** |
| `staff01` → Counter `03` order lookup / Counter `03` WS / Admin WS | `400` / `403` | **PASS** |
| Anonymous → `/ws/store-overview`, `/ws/admin` | `403` | **PASS** |
| Negative qty on `POST /orders` | `400` | **PASS** |
| Negative qty / zero qty on `POST /carts/{id}/items` | **`200` (coerced to `+1`)** | **FAIL (`BUG-003`)** |
| Negative price / zero price on `POST /admin/products` | `422` / **`201`** | **PARTIAL (`BUG-004`)** |
| Session token printed in Uvicorn WS access logs | Observed | **FAIL (`BUG-010`)** |

---

## Section I: Responsive & Browser Compatibility Results

Tested in headless Chromium `161.0.8219.4` (emulation, **not** physical mobile devices):

| Viewport | `customer_home` | `customer_cart` | `staff_dashboard` | `admin_overview` |
|---|---:|---:|---:|---:|
| `1440×900` | `0px` | `0px` | `0px` | `0px` |
| `1366×768` | `0px` | `0px` | `0px` | `0px` |
| `768×1024` | `0px` | `0px` | `0px` | `0px` |
| `390×844` | `0px` | `0px` | `0px` | `0px` |
| `360×800` | `0px` | `0px` | `0px` | `0px` |

- Landing `/` overflow: `0px` at `1440×900` and `390×844`.
- Screenshots: [05_customer_home_desktop_1440.png](docs/qa/chrome-audit/customer/05_customer_home_desktop_1440.png), [06_customer_home_360.png](docs/qa/chrome-audit/customer/06_customer_home_360.png).
- Physical iPhone Safari, physical Android Chrome/Samsung Internet, and standalone mobile PWAs: **NOT TESTED** here.

---

## Section J: Automated Test Results

- **Command (latest run on this exact commit + Stage 1 uncommitted changes):**
  ```bash
  cd backend && DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_stage1_v3.db ../.venv/bin/python -m pytest -q
  ```
- **Result:** **`118 passed, 4 warnings in 32.31s`** (`0 failed`, `0 skipped`).
- **Missing automated test coverage:** concurrent `POST /carts/{id}/items`, `/ws/cart/{id}` live updates, `price == 0` validation, negative/zero cart item quantity rejection, nonexistent `cart_id` on checkout, and PostgreSQL integration (no local `postgres`/`psql`).

---

## Section K: Complete Bug Register

| ID | Sev | Module | Endpoint / Screen | Repro / Actual | Expected | Probable Root Cause / File | Repro >1× |
|---|---|---|---|---|---|---|---|
| **BUG-001** | **P1** | Cart | `POST /api/v1/carts/{id}/items` | 10 concurrent `qty=1` requests: run 1 stalled SQLite >41s (`ReadTimeout`); run 2 returned 10× `200` with `actual_qty: 2` | `actual_qty: 10`, no stall | Read-modify-write race + no SQLite serialization/atomic upsert in `backend/app/api/v1/endpoints/carts.py:124-158` | Yes (2/2) |
| **BUG-002** | **P1** | WebSocket | `WS /api/v1/ws/cart/{cart_id}` | Connecting with owner token returns HTTP `403` | Authorized owner/staff/admin connection receives `CART_UPDATED` | `_broadcast_cart_update()` sends to `cart:{id}`, but `backend/app/api/v1/endpoints/ws.py` has no `/ws/cart/{cart_id}` handler | Confirmed |
| **BUG-003** | **P2** | Cart | `POST /api/v1/carts/{id}/items` | `quantity: -5` and `quantity: 0` return `200` and add `+1` | `400` or `422` validation error | `qty_to_add = max(1, payload.quantity)` in `carts.py:120` | Confirmed |
| **BUG-004** | **P2** | Admin | `POST /api/v1/admin/products` | `price: 0.0` returns `201 Created` | Reject `price <= 0` with `422` | Missing `gt=0` constraint on `AdminProductCreateRequest.price` | Confirmed |
| **BUG-005** | **P2** | Scanner | `/shop#scan` (fake-cam loop) | `chrome_qa_audit.js` saw `Classmate Notebook` `qty=3` across repeated video loops *(expected if video looped 3×; needs human confirmation of loop timing)* | Confirm 1 unit per distinct presentation | Test harness video loop timing (potential risk, not confirmed app bug) | Unconfirmed |
| **BUG-006** | **P2** | Scanner UI | `/shop#scan` manual entry | Unknown barcode `0000000000000` returned `404`, yet `#scannerFeedbackText` read `""` 500ms later | Visible `"not found"` feedback message | Needs check of `setScannerFeedback` / CSS visibility vs timing in `frontend/index.html` | Once |
| **BUG-007** | **P2** | Admin Analytics | `GET /api/v1/admin/analytics` | `total_revenue` (`972.3`) includes 10 unverified `PENDING` orders while `CLEARED` revenue is `0` | Clearly separate completed/verified sales vs pending paid orders | `admin_service.py:445-452` sums all `PAID` non-cancelled orders | Confirmed |
| **BUG-008** | **P2** | Orders/Cart | `POST /api/v1/orders` | `cart_id: "cart_does_not_exist"` returns `201`; idle carts stay `ACTIVE` forever | Either validate `cart_id` ownership/existence or document best-effort cleanup; add `ABANDONED` transition | `orders.py` ignores missing `c_obj`; no idle-cart expiration | Confirmed |
| **BUG-009** | **P2** | Admin / Staff | `/admin/customers`, `/admin/sessions`, `/staff/carts` | All return `404` | Customer directory, session history, active staff carts | Not yet implemented (planned Stages 2–6) | Confirmed |
| **BUG-010** | **P2** | Security/Logs | Uvicorn WS access log | Raw `?token=<64-hex>` logged on WS connections | Redact tokens or pass via cookie/subprotocol | Query-param WS auth logged verbatim by Uvicorn | Confirmed |
| **BUG-011** | **P3** | Customer UI | `/shop#scan` (`390×844`) | Floating toast overlaps `Scan Barcode` header | Clear separation above or below header | Fixed top toast position in `frontend/index.html` | Confirmed |
| **BUG-012** | **P3** | Staff UI | `/staff` (`1366×768`) | Idle header shows `"Payment ₹0 PAID ✓"`; placeholder clipped (`"Scan barcode or enter Sh"`) | Neutral idle badge; wider input/shorter placeholder | `frontend/staff.html` | Confirmed |
| **BUG-013** | **P3** | Customer UI | `/shop#scan` | Cart bar shows `"1 Items"` | `"1 Item"` singular | `frontend/index.html` | Confirmed |
| **BUG-014** | **P3** | Scanner | `html5-qrcode@2.3.8` JS mode | `UPC-E` fails in JS decoder (works in WASM as expanded `0042100005264`) | Decode `UPC-E` or document WASM option | Older ZXing-JS inside `html5-qrcode@2.3.8` | Earlier run |
| **BUG-015** | **P3** | Seed Data | `backend/app/db/init_db.py:26,39` | `8901030810536` and `8901314010529` fail GS1 EAN-13 check digits | Valid EAN-13 codes (do not mutate live DB silently) | Seed data typo | Confirmed |
| **BUG-016** | **P3** | Scanner | Rapid `navigateTo()` | One `AbortError: The play() request was interrupted` inside `html5-qrcode@2.3.8` | Clean abort without uncaught rejection | Uncaught internal `video.play()` promise | Earlier run |

*(Note: `BUG-005` is explicitly labeled an unconfirmed potential risk, not a confirmed defect.)*

---

## Section L: Feature Completion Scorecard

| Module | Feature | Status | Evidence | Bug ID |
|---|---|---|---|---|
| Customer | Registration | **PASS** | `201`, `422` empty, `409` dup | — |
| Customer | Guest login | **PASS** | Unique IDs, `403` `change-pin` | — |
| Customer | Barcode scanning (Chromium simulated) | **PARTIAL** | Live video + EAN-13/8/UPC-A/CODE-128/39 OK; `UPC-E` JS fail; unknown feedback empty | BUG-006, BUG-014 |
| Customer | Cart | **PARTIAL** | Reload persistence & totals OK; concurrent race & neg/zero qty | BUG-001, BUG-003 |
| Customer | Checkout | **PARTIAL** | Idempotency, stock, fake-price rejection OK; accepts missing `cart_id` | BUG-008 |
| Customer | Order tracking | **PASS** | Fast-Pass + live `CLEARED` update in History | — |
| Customer | My Account / profile | **NOT IMPLEMENTED** | No screen in `frontend/index.html` | — |
| Staff | Login | **PASS** | Wrong PIN `401`, cross-portal `403` | — |
| Staff | Order verification | **PASS** | Lookup, unexpected item, match, complete | BUG-012 |
| Staff | Counter isolation | **PASS** | Cross-counter lookup `400`, WS `403` | — |
| Staff | Active unsubmitted carts | **NOT IMPLEMENTED** | `/api/v1/staff/carts` → `404` | BUG-009 |
| Admin | Dashboard | **PARTIAL** | Loads & matches DB; `total_revenue` mixes pending + cleared | BUG-007 |
| Admin | Product management | **PARTIAL** | Negative price `422`, dup `400`; zero price `201` | BUG-004 |
| Admin | Staff management | **PASS** | Tab rendered; earlier pytest covers CRUD | — |
| Admin | Transactions & refunds | **PASS** | Refund `200`, blocks rescan/complete/reset (`400`) | — |
| Admin | Customer directory & sessions | **NOT IMPLEMENTED** | `404` on `/admin/customers` & `/admin/sessions` | BUG-009 |
| Backend | Counter assignment | **PASS** | Override ignored, cancelled excluded, 6× concurrent balanced (`01:2, 02:2, 04:2`) | — |
| Backend | Stock management | **PASS** | Atomic decrement, refund restore | — |
| Backend | Authentication & RBAC | **PASS** | All negative checks `401`/`403`/`409`; token log leak | BUG-010 |
| Backend | WebSocket synchronization | **PARTIAL** | Order/counter/admin WS auth OK; `/ws/cart/{id}` missing | BUG-002 |
| Database | Cart persistence | **PARTIAL** | Survives reload; concurrent race loses updates | BUG-001 |
| Database | Order consistency | **PASS** | `PRAGMA foreign_key_check` = `[]`, server totals exact | — |
| Browser | Chrome desktop (`1440`/`1366`) | **PASS** | `0px` overflow across tested screens | BUG-012 |
| Browser | Chrome mobile emulation (`768`/`390`/`360`) | **PASS** | `0px` overflow across tested screens | BUG-011, BUG-013 |
| Device | Real iPhone Safari / Android hardware | **NOT TESTED** | Requires owner's physical devices | — |

**Calculation (tested features only, excluding `NOT TESTED`):** 13 `PASS`, 7 `PARTIAL`, 0 `FAIL`, 3 `NOT IMPLEMENTED` (total 23 tracked rows; **13/23 = 56.5% fully passing, 20/23 = 87.0% working or partial**).

---

## Section M: Recommended Fix Priority

1. **Fix immediately:** `BUG-001` (atomic cart upsert / SQLite lock), `BUG-002` (authorized `/ws/cart/{cart_id}`), `BUG-003` (reject `quantity <= 0`), `BUG-004` (reject `price <= 0`).
2. **Fix before pilot testing:** `BUG-006` (verify `#scannerFeedbackText` visibility on unknown barcode), `BUG-007` (separate `CLEARED` vs `PENDING` revenue), `BUG-008` (validate `cart_id` + add `ABANDONED` status), `BUG-010` (stop logging WS tokens in query string).
3. **Fix before production:** Verify PostgreSQL (`pg_advisory_xact_lock`, SSL, migrations) against real Neon Postgres; merge `feat/counter-authority-sync` via PR after CI passes; enable GitHub branch protection and Render `checksPass`.
4. **Improvements for later:** Implement Customer `My Account`, Admin Customer Directory & Shopping Sessions, Staff Active Carts (`BUG-009`), guest-to-account linking, and minor UI polish (`BUG-011`, `BUG-012`, `BUG-013`).

---

## Section N: Final Verdict

- **Can a new customer complete shopping?** **Yes** (with single-device sequential scanning).
- **Can a customer scan products reliably?** **Simulated yes** on EAN-13/8/UPC-A/CODE-128/39 in Chromium; **real iPhone & Android hardware not yet verified**.
- **Does the cart persist correctly?** **Yes on reload**, **NO under concurrent add bursts** (`BUG-001`).
- **Does checkout work?** **Yes** (Demo Payment only; server-authoritative pricing, stock, idempotency).
- **Is counter assignment controlled by the backend?** **Yes on `feat/counter-authority-sync`** (still `preferred_counter`-overridable on `main` `a4dd90a` until merged).
- **Can staff verify orders?** **Yes** (counter-isolated, discrepancy catch, clearance works).
- **Can customers see updated order status?** **Yes** (`#FS-70A862` updated to `✓ Cleared` in History).
- **Can the admin manage the store?** **Partially** (catalog/counters/staff/transactions/refunds work; Customer Directory & Sessions views are not implemented).
- **Does real-time synchronization work?** **Partially** (order/counter/admin WS work; cart WS channel `/ws/cart/{id}` is missing).
- **Are there security or data consistency risks?** **Yes:** `BUG-001` (lost cart updates / SQLite stall), `BUG-003` (neg/zero cart qty), `BUG-004` (zero price), `BUG-010` (WS tokens in access logs).
- **Ready for a real supermarket demonstration?** **Ready for a controlled single-customer demo**, **not ready** for an unmonitored multi-customer pilot until `BUG-001`–`BUG-004` and real-device + Neon Postgres tests pass.
- **Next most important development task:** Fix `BUG-001` (`carts.py` atomic upsert / concurrency), `BUG-002` (authorized `/ws/cart/{id}`), `BUG-003`, and `BUG-004`, then resume Stage 2 (`users`/`carts`/`orders` additive migrations + guest-to-account linking).
