# SHOPFAST — Stage 3 Report: Customer Accounts, Shopping Sessions & Customer Experience

> **Date:** 2026-12-24  
> **Branch:** `feat/counter-authority-sync` (base `a4dd90a`, tracking `origin-ssh/main`)  
> **Git actions taken:** None. **No commit, push, merge, deploy, reset, or Stage 4 changes were made.** All prior Stage 1, Stage 2, priority fixes, demo payment work, reports, and `docs/archive/` renames were preserved intact.

---

## Status Summary

| Category | Items |
|---|---|
| **Implemented and verified** (SQLite + pytest + headless Chromium `161.0.8219.4`) | Customer registration/login/logout with optional `email` & `phone`; profile view/edit (`PATCH /api/v1/customer/profile`); customer isolation & guest restrictions; `ShoppingSession` lifecycle (`ACTIVE`/`CHECKOUT`/`COMPLETED`/`ABANDONED`/`EXPIRED`) with idempotent recovery & 5× concurrent multi-tab check; configurable expiry (`SHOPPING_SESSION_EXPIRE_MINUTES=120`) + `autoflush=False` fix; safe atomic guest-to-registered linking (revokes guest tokens, merges overlapping active carts capped at stock, no duplicate orders/payments); Customer `My Account` (`#screen-account`) & Home session pill; `BUG-006` unknown-barcode warning persistence fix; `BUG-009` admin-only `/admin/customers`, `/admin/customers/{id}` (real stored timeline), `/admin/sessions`, `/admin/carts` + Admin **Customers & Sessions** tab; `ws.onopen` phantom-cart race fix; additive legacy SQLite migration test; `151 passed` pytest suite; 22-step Chrome demo with `0px` overflow at 5 viewports (`1440×900`, `1366×768`, `768×1024`, `390×844`, `360×800`). |
| **Implemented but not fully verified** | PostgreSQL `SELECT ... FOR UPDATE` row-locking paths in `shopping_session_service.py` and `carts.py` (written for PG dialect; not executed against a live Postgres server); `SESSION_UPDATED` WS event delivery under real multi-device network loss/reconnect; `frontend/index.html` full camera video decoding in Stage 3 (sandbox had no external internet so CDN `html5-qrcode` did not load in this run, though Stage 0–2 fake-camera tests already verified decoding earlier). |
| **Not implemented** | `/api/v1/staff/carts` (deliberately NOT exposed to counter staff to keep customer personal accounts/unsubmitted baskets admin-only, per Stage 3 privacy rules); multi-store `Store` table (out of scope — single-store only); real payment gateway (prohibited — DEMO only); password reset / email-OTP verification. |
| **Blocked by environment** | Live **PostgreSQL** migration & concurrency verification (`psql`/`postgres`/`docker` not installed locally); physical **iPhone Safari**, **Android Chrome**, **Samsung Internet**, and **installed PWA** testing (requires owner's physical devices); external CDN fonts/`html5-qrcode` in sandboxed headless Chromium (`net::ERR_INTERNET_DISCONNECTED`). |

---

## 1. Initial Git Status and Branch

- **Branch:** `feat/counter-authority-sync`
- **HEAD:** `a4dd90a` (tracking `origin-ssh/main`)
- **Pre-existing uncommitted changes preserved:** 28 modified files (Stage 1 counter authority, priority fixes `BUG-001`–`BUG-004`, Demo Payment, Stage 1 checkout sync, Stage 2 orchestration), 3 staged renames into `docs/archive/`, 5 prior QA/stage reports, `docs/qa/`, and Stage 1–2 untracked backend/test files.
- **Note:** `scanner-bench/` remains excluded via `.git/info/exclude`.

## 2. Existing Architecture Inspected

- **Auth & identity:** `backend/app/api/v1/endpoints/auth.py`, `backend/app/schemas/auth.py`, `backend/app/models/user.py`, `backend/app/models/session.py` (`UserSession` bearer tokens; guests already received unique `guest_<hex>` accounts).
- **Cart, checkout, payment, WS:** `carts.py` (SQLite `_sqlite_cart_locks` + PG `FOR UPDATE`), `orders.py` (`get_counter_lock`, `BUG-008` `cart_id` check), `payments.py` (atomic `DEMO`/`SIMULATED_SUCCESS` + post-payment counter assignment), `ws.py` (`/ws/cart/{cart_id}`, `/ws/order/{n}`, `/ws/counter/{n}`, `/ws/admin`, `/ws/store-overview`), `main.py` (`_orchestration_maintenance_loop`, `_TokenRedactionFilter`).
- **Frontend:** `frontend/index.html` (`handleBarcodeScanned`, `setScannerFeedback`, `addProductToCart`, `continueAsGuest`, `rehydrateCart`, `ws.onopen`, `loadHistory`, bottom nav), `frontend/admin.html` (`switchAdminTab`, sidebar nav, modal patterns), `frontend/staff.html` (verification endpoints `/staff/verify/{lookup,scan,complete}`).
- **Gaps confirmed:** No `email`/`phone`/`is_guest` columns on `User`, no `user_id`/`shopping_session_id` on `Cart`, no `shopping_sessions` table, no guest-to-account linking, no `My Account` screen, no `/admin/customers`, `/admin/sessions`, or `/admin/carts` (`BUG-009`), and background valid scans / WS-open races could wipe `#scannerFeedbackCard` (`BUG-006`) or create phantom empty carts.

## 3. Files Changed

**New files (Stage 3):**
- [shopping_session.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/shopping_session.py) — `ShoppingSession` SQLAlchemy model & status constants.
- [customer.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/customer.py) — customer profile, session, guest-link, and admin customer/cart schemas + email/phone validators.
- [shopping_session_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/shopping_session_service.py) — session recovery, expiry, abandon, checkout/payment transitions, and atomic guest-to-registered linking.
- [test_stage3_customer_accounts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage3_customer_accounts.py) — Stage 3 regression & legacy SQLite migration tests.
- [SHOPFAST_STAGE_3_CUSTOMER_ACCOUNTS_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_3_CUSTOMER_ACCOUNTS_REPORT.md) — this report.

**Modified files (Stage 3):**
- [user.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/user.py) — added `email`, `phone`, `is_guest` (reused `last_seen_at`).
- [cart.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/cart.py) — added `user_id` and `shopping_session_id` FKs (kept `customer_identifier` synced).
- [__init__.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/__init__.py) — exported `ShoppingSession`.
- [config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py) — added `SHOPPING_SESSION_EXPIRE_MINUTES: int = 120`.
- [init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py) — registered `ShoppingSession`, added additive `users`/`carts` column migrations + idempotent guest backfill.
- [main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) — called `expire_stale_sessions(db)` in the 60s maintenance loop.
- [auth.py (schema)](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/schemas/auth.py) — added optional `email`, `phone`, `guest_token` on register; `guest_token` on login; profile metadata fields.
- [auth.py (endpoint)](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/auth.py) — email uniqueness check, `is_guest=True` on `/guest`, `last_seen_at` tracking, optional inline guest linking on `/register` & `/login`.
- [customer.py (endpoint)](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/customer.py) — added `/profile` (`GET`/`PATCH`), `/sessions/current`, `/sessions/abandon`, `/sessions`, `/payments`, `/link-guest`.
- [carts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/carts.py) — `user_id`-aware ownership, `409` on mutating `COMPLETED` carts, `touch_session_for_cart` hook on mutations.
- [orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py) — `user_id`-aware cart ownership check, `sync_session_on_checkout` hook.
- [payments.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/payments.py) — `complete_session_for_order` hook + post-commit `SESSION_UPDATED` WS broadcast on `cart:{id}`.
- [ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py) — `user_id`-aware ownership check in `_authorize_cart_ws`.
- [admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) — added `GET /admin/customers`, `GET /admin/customers/{user_id}`, `GET /admin/sessions`, `GET /admin/carts` (`BUG-009`).
- [index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) — `BUG-006` feedback persistence fix, `ws.onopen` phantom-cart fix, `syncActiveSession()`, Home session pill, optional email/phone on register, inline `guest_token` linking, `formatOrderLifecycle()`, `#screen-account` (`My Account` + profile edit + sessions + demo payments + abandon trip), drawer link & header pill routing.
- [admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) — added **Customers & Sessions** tab (`Customers` / `Shopping Sessions` / `Active Carts`), KPI strip, search/type/status filters, inactive/linked guest label, Customer Detail modal with stored timeline & wrapped email/phone grid.

## 4. Database Changes and Migration Details

All migrations are **strictly additive** (no destructive drops or resets):
- **`users`:** added `email VARCHAR(255) DEFAULT NULL`, `phone VARCHAR(32) DEFAULT NULL`, `is_guest BOOLEAN DEFAULT FALSE` (+ idempotent backfill setting `is_guest = TRUE` where `username = 'guest'` or `username LIKE 'guest_%'`). `last_seen_at` was already added in Stage 2 and is reused for customer activity.
- **`carts`:** added `user_id INTEGER` (FK `users.id` on PostgreSQL, `ON DELETE SET NULL`), `shopping_session_id INTEGER DEFAULT NULL`. `customer_identifier` remains populated for backward compatibility.
- **`shopping_sessions` (new table via `create_all`):** `id`, `session_code` (unique indexed), `user_id` (FK `users.id`, indexed), `is_guest`, `cart_id` (FK `carts.id` nullable, indexed), `order_id` (FK `orders.id` nullable, indexed), `status` (indexed: `ACTIVE`, `CHECKOUT`, `COMPLETED`, `ABANDONED`, `EXPIRED`), `started_at`, `last_activity_at`, `expires_at` (indexed), `completed_at`, `created_at`, `updated_at`.
- **Legacy migration verified:** `test_additive_migration_on_legacy_sqlite_schema` created a pre-Stage-3 SQLite DB with `guest_legacy99` and `cart_legacy99`, ran `init_db()`, and confirmed all new columns/tables exist, `guest_legacy99.is_guest == 1`, and legacy rows were preserved.
- **Note on email uniqueness:** Because SQLite forbids `ALTER TABLE ADD COLUMN ... UNIQUE`, email uniqueness among active accounts is enforced inside `auth.py` and `customer.py` (`409 Conflict`). A PostgreSQL partial unique index can be added during PostgreSQL staging if needed.

## 5. APIs Added or Modified

- **Modified:** `POST /api/v1/auth/register` (optional `email`, `phone`, `guest_token`), `POST /api/v1/auth/login` (optional `guest_token`), `POST /api/v1/auth/guest` (`is_guest=True`), `GET /api/v1/auth/me` (profile metadata), `POST/PATCH/DELETE /api/v1/carts/*` (session touch, `user_id` check, `409` on `COMPLETED` cart), `POST /api/v1/orders` (`CHECKOUT` session link), `POST /api/v1/orders/{n}/pay` (`COMPLETED` session link + `SESSION_UPDATED` WS).
- **Added (Customer):** `GET /api/v1/customer/profile`, `PATCH /api/v1/customer/profile`, `GET /api/v1/customer/sessions/current`, `POST /api/v1/customer/sessions/abandon`, `GET /api/v1/customer/sessions`, `GET /api/v1/customer/payments`, `POST /api/v1/customer/link-guest`.
- **Added (Store Admin only — `require_store_admin`):** `GET /api/v1/admin/customers`, `GET /api/v1/admin/customers/{user_id}`, `GET /api/v1/admin/sessions`, `GET /api/v1/admin/carts`.

## 6. Authentication and Authorization Changes

- All customer endpoints require `get_current_user` and derive identity exclusively from the bearer session token (client-supplied `user_id`, `role`, or `is_guest` fields are ignored).
- Guest accounts are blocked from `PATCH /api/v1/customer/profile` (`403`) and cannot link another guest (`400`).
- `POST /api/v1/customer/link-guest` verifies the `guest_token` against `UserSession`, checks expiry (`401`), requires `is_guest=True` and `role == "customer"` (`403` for registered/staff/admin tokens), forbids self-linking (`400`), and revokes all tokens on the retired guest account (`is_active=False`).
- Admin customer, session, and active-cart endpoints enforce `require_store_admin`; customers and counter staff receive `403` and unauthenticated callers receive `401`. No `pin_hash`, `pin_salt`, or tokens are returned.
- Counter assignment authority (`ALLOW_COUNTER_OVERRIDE=False`) and Stage 1/2 staff counter isolation are unchanged.

## 7. Customer Account Functionality

- `My Account` (`#screen-account`) displays account type (`Registered`/`Guest`), contact details, member-since and last-active timestamps, totals (`Orders`, `Sessions`, `Demo Spend`), profile editing (`display_name`, `email`, `phone` for registered users), shopping session history with `End Active Trip` action, and clearly labelled `DEMO` simulated payment history.
- Guests see a clean prompt inside `My Account` to create an account or sign in and link their existing trip.
- Order History and Fast-Pass now display server-derived lifecycle labels (`Payment pending`, `Demo payment successful · Waiting for counter assignment`, `Counter XX assigned`, `Staff verification in progress`, `Staff assistance required`, `Order cleared`).

## 8. Shopping Session Lifecycle

- States: `ACTIVE` → `CHECKOUT` (deferred order created) → `COMPLETED` (demo payment confirmed), plus `ABANDONED` (explicit abandon) and `EXPIRED` (past `expires_at`, `SHOPPING_SESSION_EXPIRE_MINUTES=120`).
- Idempotent recovery: `GET /api/v1/customer/sessions/current` returns the exact same `session_code` and `cart_id` across refreshes and 5× concurrent calls (per-event-loop SQLite lock + PG row lock).
- Bug caught and fixed during Stage 3 testing: `async_session_maker` sets `autoflush=False`, so `expire_stale_sessions()` initially failed to flush `EXPIRED` before the next `SELECT` inside `get_or_create_active_session()`. Added `if stale: await db.flush()`.
- Completed sessions and paid orders are never reopened; abandoned/expired sessions never touch settled orders.

## 9. Guest-to-Account Linking

- Supports inline linking via `guest_token` on `/auth/register` and `/auth/login`, plus standalone `POST /api/v1/customer/link-guest`.
- Atomically transfers `orders`, `payments`, `shopping_sessions` (preserving `is_guest=True` as historical origin), and `carts` without duplicating rows.
- Overlapping `ACTIVE` carts merge item quantities capped at live `Product.stock_qty` and retire the extra guest cart as `ABANDONED` so at most one `ACTIVE` cart remains.
- Retires the guest user (`is_active=False`) and deletes its `UserSession` rows so old tokens cannot be replayed.

## 10. Customer UI Improvements

- Exact ShopFast theme, logo, colors, typography, scanner screen, and 5-item bottom nav (`Home`, `Scan`, `Cart`, `Pass`, `History`) were preserved.
- Added Home session status pill (`Session SES-XXXX · ACTIVE | My Account ›`), optional `EMAIL`/`PHONE` fields on register, `My Account` drawer entry (and registered header pill shortcut), and `#screen-account`.
- Fixed a subtle `ws.onopen` race caught visually in `09_admin_active_carts.png`: previously `ws.onopen` fired `rehydrateCart()` before `syncActiveSession()` returned the authoritative `cart_id`, creating a phantom empty cart with no session. Fixed in 1 line (`if (state.session && state.cartId) rehydrateCart();`).

## 11. Admin Customer and Session Management

- Added **Customers & Sessions** tab (`tab-customers`) to [admin.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/admin.html) matching existing ShopFast dark-navy sidebar, KPI cards, table cards, and modal styles.
- Sub-views: **Customers** (search by name/username/email/phone, filter `All`/`Registered`/`Guests`, inactive linked-guest badge), **Shopping Sessions** (filter by status + search), **Active Carts** (real unsubmitted baskets bound to sessions).
- **Customer Detail Modal:** profile stats, orders, sessions, and strictly factual chronological timeline built only from stored timestamps and `OrderAssignmentLog` rows (no invented events). Fixed email/phone touch spacing caught during screenshot review.

## 12. BUG-006 and BUG-009 Resolution Status

- **`BUG-006` (unknown barcode feedback):** **FIXED & VERIFIED.** Added `aria-live="polite"` on `#scannerFeedbackCard`, clearer wording (`Barcode "<code>" was not found in this store catalog. Try again or search by product name.`), and a 4-second timestamp guard in `addProductToCart()` so background auto-scans cannot silently wipe a recent `warn`/`error` alert. Verified visually in [02_scanner_unknown_barcode_bug006.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/02_scanner_unknown_barcode_bug006.png).
- **`BUG-009` (customer directory, sessions & active carts):** **FIXED & VERIFIED (admin-only).** Implemented `/api/v1/admin/customers`, `/api/v1/admin/customers/{user_id}`, `/api/v1/admin/sessions`, `/api/v1/admin/carts`, and the Admin UI tab. `/api/v1/staff/carts` was intentionally omitted to prevent exposing arbitrary customer personal data to counter staff (`403` on admin routes).

## 13. Automated Test Results

- **Inline script syntax check (`node --check`):** All 12 inline `<script>` blocks across `frontend/index.html` (4), `frontend/staff.html` (5), and `frontend/admin.html` (3) passed (`OK`).
- **Full backend pytest suite** (`DATABASE_URL=sqlite+aiosqlite:////tmp/shopfast_s3_full.db ../.venv/bin/python -m pytest -q`):
  - **`151 passed, 23 warnings in 81.55s (0:01:21)`** (0 failed, 0 skipped; up from `146` in Stage 2).
  - Includes 5 new test functions in `test_stage3_customer_accounts.py` covering auth/profile/isolation, session recovery/5× multi-tab/expiry/abandon/completion, guest-to-account linking + overlapping cart merge + negative checks, admin directory/sessions/carts/timeline + RBAC, and additive migration on a legacy SQLite DB.
  - Warnings are pre-existing Starlette/SQLAlchemy deprecation notices (`noload`, `HTTP_422_UNPROCESSABLE_ENTITY`, `TestClient`).

## 14. Chrome Demonstration Results

Ran `scanner-bench/stage3_chrome_demo.js` (isolated SQLite `/tmp/shopfast_s3_chrome.db`, port `8025`, headless Chromium **`161.0.8219.4`**):

- **Steps 1–3 (Guest start & session):** `SES-B3A76EAE0451`, `cart_6c132e36f15844e3`, `isGuest: true`, banner `"Session SES-B3A76EAE0451 · ACTIVE"` — **PASS**.
- **Step 22 (`BUG-006` unknown barcode `0000000000000`):** `shown: true`, text `"Barcode \"0000000000000\" was not found in this store catalog. Try again or search by product name."` — **PASS**.
- **Steps 4–8 (Add Maggi ×2, Notebook ×1, reload):** `sameSession: true`, `sameCart: true`, exact items persisted — **PASS**.
- **Steps 9–12 (Double-click Demo Pay → counter assigned):** order **`FS-E6D4DD`**, `counter: "03"`, `DEMO` / `SIMULATED_SUCCESS`, ref `DEMO-70A13FBCE1`, `₹139.35`, auto-created next session `SES-757AD12A82D6` — **PASS**.
- **Steps 13–15 (Staff verify & clear → Customer History):** `staff03` returned `200` / `CLEARED`; History displayed `✓ Cleared` — **PASS**.
- **Steps 16–18 (Register & link guest → My Account):** `Stage3 Demo Shopper` (`@s3demo_sbqxp`), `orders: 1`, `sessions: 2`, `paymentsCount: 1` — **PASS**.
- **Steps 19–21 (Admin search, timeline, active carts, sessions):** found linked customer, real chronological timeline verified (`adminCustomerTimelineOk: true`), second guest's active cart visible (`1 item(s)` / `₹26.25`), **0 phantom sessionless carts** — **PASS**.
- **Security & negative checks:** `crossCustomerCartBlocked: true` (`403`), `duplicateOrderPrevented: true`, `rawTokenLeakedInServerLog: false`, `pageErrors: []`, only expected `404` on `/products/barcode/0000000000000`. *(External CDN `net::ERR_INTERNET_DISCONNECTED` console entries occurred solely because the test sandbox has no outbound internet.)*
- **Responsive overflow check (`0px` overflow on all 10 checks):**
  - Customer `My Account`: `1440×900`, `1366×768`, `768×1024`, `390×844`, `360×800` → **`0px`**.
  - Admin `Customers & Sessions`: `1440×900`, `1366×768`, `768×1024`, `390×844`, `360×800` → **`0px`**.

## 15. Screenshots and Their Locations

Saved in [docs/qa/stage3-accounts/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/):
- [01_guest_home_session.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/01_guest_home_session.png)
- [02_scanner_unknown_barcode_bug006.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/02_scanner_unknown_barcode_bug006.png)
- [03_cart_after_reload.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/03_cart_after_reload.png)
- [04_demo_paid_counter_assigned.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/04_demo_paid_counter_assigned.png)
- [05_customer_history_cleared.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/05_customer_history_cleared.png)
- [06_customer_my_account_linked.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/06_customer_my_account_linked.png)
- [07_admin_customers_directory.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/07_admin_customers_directory.png)
- [08_admin_customer_detail_timeline.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/08_admin_customer_detail_timeline.png)
- [09_admin_active_carts.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/09_admin_active_carts.png)
- [10_admin_sessions_view.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/10_admin_sessions_view.png)
- [stage3_chrome_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage3-accounts/stage3_chrome_results.json)

## 16. Remaining Bugs

- **`BUG-007` (earlier audit):** Admin legacy revenue KPI fields remain as adjusted in Stage 1/2 (demo vs real separated).
- **`BUG-011` / `BUG-012` / `BUG-013` / `BUG-014` / `BUG-015` (minor P3 from earlier audit):** Mobile toast overlaps scan header (visible in `02`/`05`/`06` screenshots), idle `/staff` header pill wording, minor `"1 Items"` grammar in cart bar, `UPC-E` limit in `html5-qrcode@2.3.8` JS decoder, two invalid GS1 check digits in seed data.
- **Timeline ordering nuance:** Because `created_at` timestamps on SQLite default to 1-second resolution (`CURRENT_TIMESTAMP`), events created inside the same second (e.g. `Order cleared` vs `Customer account created`) may share identical timestamps. Not invented — strictly reflects stored timestamps.
- **`/api/v1/staff/carts`:** Intentionally not implemented to preserve customer privacy against counter staff browsing unsubmitted baskets.

## 17. PostgreSQL Testing Status

- **NOT RUN locally.** Neither `postgres`, `psql`, nor `docker` is installed in this environment.
- PostgreSQL compatibility was considered (`SELECT ... FOR UPDATE` in `shopping_session_service.py` and `carts.py`, `ts_type = "TIMESTAMP"`, naive UTC writes via `utc_now_naive()`, FK clause guarded by dialect, no SQLite-only `UNIQUE` in `ALTER TABLE`). Real PostgreSQL migration and multi-worker concurrency tests remain required before production launch.

## 18. Physical-Device Testing Limitations

- **NOT TESTED** on physical iPhone Safari, iOS PWA, Android Chrome, Samsung Internet, or Android PWA. Follow [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md) on real hardware before pilot use.

## 19. Production Risks

1. **Single-process SQLite locking:** `_sqlite_session_locks`, `_sqlite_cart_locks`, and `get_counter_lock` protect only a single Python worker. Multi-worker deployments **must** use PostgreSQL.
2. **Email uniqueness race without DB constraint:** App-level uniqueness checks on `users.email` should be paired with a partial unique index on PostgreSQL (`WHERE email IS NOT NULL AND is_active = TRUE`).
3. **WS query-string tokens:** Access logs redact `?token=...`, yet moving to short-lived tokens or cookie/subprotocol auth is recommended before wide rollout.
4. **Offline / CDN dependency:** `html5-qrcode` and fonts load from CDN; store Wi-Fi/internet loss blocks camera library loading on cold cache.
5. **Unverified Render/Neon production environment:** Run migrations and smoke tests on staging PostgreSQL before promoting `feat/counter-authority-sync` to `main`.

## 20. Recommended Next Stage

After owner review of Stage 3 (and explicit approval before committing/pushing `feat/counter-authority-sync`):
1. Run migration, concurrency, session-linking, and orchestration tests against a real **PostgreSQL** database (e.g., Render/Neon staging).
2. Complete real-device **iPhone Safari + Android Chrome** scanner verification using [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md).
3. Add a PostgreSQL partial unique index for active `users.email`, sub-second UTC precision for timeline events, and self-host `html5-qrcode` so scanner cold load survives flaky store internet.
4. Polish minor P3 UI items (`BUG-011` toast placement on mobile, `BUG-012` idle `/staff` header pill, `BUG-013` singular `"1 Item"`).
