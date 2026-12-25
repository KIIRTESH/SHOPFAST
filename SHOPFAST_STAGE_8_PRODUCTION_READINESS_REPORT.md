# SHOPFAST — Stage 8 Production Readiness Report

> **Date:** 2026-12-25  
> **Branch:** `feat/counter-authority-sync` (base `a4dd90a`, tracking `origin-ssh/main`)  
> **Prerequisite Report:** [SHOPFAST_STAGE_7_REAL_DEVICE_READINESS_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_7_REAL_DEVICE_READINESS_REPORT.md)  
> **Git actions taken:** None. **No commit, push, merge, deploy, data reset, or Stage 9 work performed.**

---

## Final Production Readiness Gate Decision

**`CONDITIONAL PASS`**

- **Why code & automated checks pass:** All **171 backend pytest tests passed** (0 failed, 0 skipped), all **12 inline JS `<script>` blocks** passed syntax checks, cold-start offline local `Html5Qrcode` loading (`frontend/vendor/html5-qrcode.min.js`) passed **with zero Playwright route interception**, security/rate-limiting/naive-UTC-PG fixes were verified, and the full 3-role desktop/tablet/mobile Chromium acceptance journey passed with `0` uncaught errors and `0px` horizontal overflow.
- **Why production rollout stays blocked until staging checks run (`CONDITIONAL PASS`, not `PASS`):**
  1. Real **PostgreSQL** (`psql`/`postgres`/`docker`) is unavailable locally (**`NOT TESTED`**).
  2. Physical **iPhone Safari, Android Chrome/Samsung Internet, installed PWAs, and USB/Bluetooth barcode wands** cannot run inside Linux headless Chromium (**`NOT TESTED`**; camera checks are **`SIMULATED`**).
  3. **Multi-worker WebSockets** (`uvicorn --workers > 1`) have in-memory per-process rooms and do **not** relay broadcasts across workers until Redis Pub/Sub or PostgreSQL `LISTEN`/`NOTIFY` is added.

---

## 1. Documentation Deliverables

1. [SHOPFAST_STAGE_8_PRODUCTION_READINESS_REPORT.md](file:///home/kiirtesh/SHOPFAST/shopfast/SHOPFAST_STAGE_8_PRODUCTION_READINESS_REPORT.md) (this report)
2. [docs/qa/stage8/production_defect_register.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/production_defect_register.md)
3. [docs/qa/stage8/security_audit.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/security_audit.md)
4. [docs/qa/stage8/postgresql_verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/postgresql_verification.md)
5. [docs/qa/stage8/deployment_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/deployment_checklist.md)
6. [docs/qa/stage8/backup_recovery_plan.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/backup_recovery_plan.md)
7. [docs/qa/stage8/offline_readiness.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/offline_readiness.md)
8. [docs/qa/stage8/manual_device_testing.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/manual_device_testing.md)

---

## 2. Files Inspected & Changed in Stage 8

**Inspected:** `render.yaml`, `Procfile`, `requirements.txt`, `.gitignore`, `.github/workflows/ci.yml`, `backend/app/core/{config,auth}.py`, `backend/app/db/{session,init_db}.py`, `backend/app/main.py`, `backend/app/models/{session,user,product,order,payment,inventory_audit_log,product_price_history}.py`, `backend/app/api/v1/endpoints/{auth,ws,orders,payments,products,staff,admin,customer}.py`, `backend/app/services/{websocket_manager,admin_service,orchestration_service,inventory_service,shopping_session_service}.py`, `frontend/{index,staff,admin,landing}.html`.

**Added / Modified in Stage 8:**
- [backend/app/core/auth.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/auth.py) — `session_expires_at()` changed from tz-aware to tz-naive UTC (`TIMESTAMP WITHOUT TIME ZONE` PG fix).
- [backend/app/api/v1/endpoints/auth.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/auth.py) — `UserSession.created_at=utc_now_naive()` PG fix + per-`(client_ip, username)` failed-login rate limiting (`15` failures / `120s` → `429`).
- [backend/app/api/v1/endpoints/admin.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/admin.py) & [backend/app/services/admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py) — `UserSession.expires_at > now` changed to tz-naive UTC PG queries.
- [backend/app/core/config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py) — production guard forces `DEBUG=False`, keeps `ALLOW_COUNTER_OVERRIDE=False`, warns if SQLite or `ALLOW_DEFAULT_CREDENTIALS=True` is active in `production`.
- [backend/app/db/init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py) — `_pg_startup_lock()` using `pg_advisory_lock(73019499)` to serialize multi-worker PostgreSQL startup migrations/seeding.
- [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) — `pg_try_advisory_xact_lock(73019455)` in `_orchestration_maintenance_loop()`, `X-Request-ID` & timing log middleware, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, sanitized production `500` handler, and WS metrics on `/health`.
- [frontend/vendor/html5-qrcode.min.js](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/vendor/html5-qrcode.min.js) (`367 KB`, SHA-256 `660b12437b1d747e3e68b8be0685c08cb728140110ad213f167b14b66f8b1d8e`) + [frontend/index.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/index.html) + [frontend/staff.html](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/staff.html) — local `/static/vendor/html5-qrcode.min.js` loaded first with `defer` on non-blocking CDN scripts (`qrcodejs`, `JsBarcode`, `confetti`).
- [.env.example](file:///home/kiirtesh/SHOPFAST/shopfast/.env.example) — clean configuration template (zero secrets).
- [backend/tests/test_stage3_customer_accounts.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage3_customer_accounts.py) (`L331` tz-naive fix) & [backend/tests/test_stage8_production_readiness.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage8_production_readiness.py) (5 new regression tests).

---

## 3. Architecture, Database & WebSocket Findings

- **PostgreSQL P0/P1 fix discovered by audit:** `UserSession.created_at` and `UserSession.expires_at` map to `TIMESTAMP WITHOUT TIME ZONE` on PG, yet `auth.py` and `core/auth.py` wrote tz-aware `datetime.now(timezone.utc)` and `admin.py`/`admin_service.py` queried `UserSession.expires_at > datetime.now(timezone.utc)`. Silent under SQLite; fatal `asyncpg.exceptions.DataError` under PostgreSQL. Fixed across all call sites.
- **Database Migration Strategy & Alembic Evaluation:** See [postgresql_verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/postgresql_verification.md). Because `render.yaml` deploys directly via `pip install -r requirements.txt` and single-container `init_db()` cleanly inspects columns inside `begin_nested()` savepoints with PG partial indexes and a new `_pg_startup_lock()` advisory lock, Alembic was **not** added blindly in Stage 8 (preserving zero extra dependencies). A formal Alembic baseline transition trigger is documented once schema changes beyond additive columns/indexes are introduced.
- **WebSocket & Multi-Worker Reality:** `ConnectionManager` ([websocket_manager.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/websocket_manager.py)) is process-local (`ws_mode: "in_memory_single_worker"`). Empirical 2-worker Uvicorn test (`task-2357`, port `8031`) confirmed HTTP APIs (`authAndOrderAcross2Workers: true`) work across 2 workers on shared DB, while cross-worker WS push delivery returned **`0` events** across 4 orders (`wsEventsReceivedAcross4OrdersIn2WorkerPool: 0`), and a second clean `--workers 2` boot on SQLite (`task-2366`) hit expected SQLite startup write contention. **Rule:** run single worker on SQLite / Render free plan; require Redis Pub/Sub before enabling `--workers > 1` with live WebSockets. Frontends recover full state cleanly on `ws.onopen` reconnect.

---

## 4. Verification Classification Summary

| Verification Item | Status | Observed Evidence |
|---|---|---|
| Full backend test suite (SQLite isolated `/tmp/shopfast_s8_full3.db`) | **PASS** | `171 passed, 24 warnings in 100.90s (0:01:40)` (incl. 5 Stage 8 tests) |
| Inline JS syntax (`vm.Script`) | **PASS** | `index.html` (4), `staff.html` (5), `admin.html` (3) — `12/12` OK |
| Security headers, request IDs, brute-force `429`, prod `500` masking | **PASS** | Verified in `test_stage8_production_readiness.py` |
| Cold-start offline `Html5Qrcode` bundle (no intercept) | **PASS** | `customerHtml5QrcodeLoadedNoIntercept: true`, `staffHtml5QrcodeLoadedNoIntercept: true` |
| Full 3-role Customer → Staff → Admin Chrome journey | **PASS** | Guest register-link, refresh recovery, DEMO pay, discrepancy escalate/resolve, clear (`analyticsCleared: "1"`, `analyticsDemoVol: "₹96.30"`), RBAC `403`, logout `401`, `0px` overflow across `1440×900`, `1366×768`, `768×1024`, `390×844` |
| Barcode camera scanning (`fake_cam.y4m`) & UPC-E `01234565` `scanFile` | **SIMULATED** | `cameraStartedLocalOffline: true`, `upceEmpirical.jsFallbackResult.decoded: true` (Playwright synthetic feed/PNG) |
| 2-worker Uvicorn local HTTP vs cross-worker WS check (`SQLite`) | **FAIL (WS across workers) / PASS (API in `task-2357`)** | Confirmed `wsEventsReceivedAcross4OrdersIn2WorkerPool: 0`; 2nd cold SQLite 2-worker boot failed startup (`task-2366`) |
| Live PostgreSQL (`init_db`, pytest, multi-worker concurrency) | **NOT TESTED** | No `psql`, `postgres`, or `docker` in environment |
| Physical iPhone Safari, Android Chrome, Samsung Internet, PWA, barcode wand | **NOT TESTED** | See [manual_device_testing.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/manual_device_testing.md) |

---

## 5. Saved Evidence Screenshots

Saved in [docs/qa/stage8/](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/):
- [01_s8_customer_pass_mobile_390.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/01_s8_customer_pass_mobile_390.png) — Customer Fast-Pass (`DEMO • SIMULATED_SUCCESS`, `Counter 03`, `FS-39CD3C`) at `390×844`.
- [02_s8_staff_mobile_390.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/02_s8_staff_mobile_390.png) — Staff mobile verification at `390×844` showing vertical `#toastContainer` stack.
- [03_s8_admin_analytics_1440.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/03_s8_admin_analytics_1440.png) — Admin Business Analytics showing `1` cleared order, `₹96.30` Demo Volume (`Real revenue: ₹0.00`), `0s / 2.2s` verify/wait.
- [stage8_qa_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/stage8_qa_results.json)
