# SHOPFAST — Stage 9 Supervised Pilot Go / No-Go Checklist

> **Current Stage 9 Gate Status:** **`CONDITIONALLY READY`** (Preparation complete; named infrastructure, backup, and physical-hardware prerequisites below must reach **`PASS`** before opening the pilot to store shoppers.)

---

## A. Code & Simulated Automation Gates (Verified Baseline)

- [x] Stage 8 backend test suite green (`171 passed, 24 warnings in 100.90s`).
- [x] All 12 inline frontend scripts syntax-clean (`vm.Script` OK).
- [x] Cold-start offline `Html5Qrcode` bundle (`/static/vendor/html5-qrcode.min.js`) verified without internet.
- [x] Customer UI `0px` horizontal overflow (`360px`–`1440px`), Staff & Admin full acceptance verified in headless Chromium `161.0.8219.4`.
- [x] Security headers, brute-force `429` login rate limit, RBAC (`401`/`403`), atomic payment/refund/expiry guards verified.
- [x] Real payments remain disabled (**DEMO / SIMULATED** only); counter selection remains backend-authoritative.

## B. Hard Pre-Pilot Prerequisites (MUST Pass Before Store Open)

- [ ] **Git & Owner Approval:** Owner reviews uncommitted changes on `feat/counter-authority-sync`, approves commit/merge to `main`, and confirms Render auto-deploy finishes healthy (`/health` returns `200`, `database: connected`).
- [ ] **PostgreSQL Staging Verification (`NOT TESTED` locally):** Run [postgresql_verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/postgresql_verification.md) on real PostgreSQL (idempotent double `init_db()`, full pytest suite, multi-checkout/refund/expiry concurrency).
- [ ] **Managed PostgreSQL Backup Active:** Automated snapshots + tested restore verified per [backup_recovery_plan.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/backup_recovery_plan.md).
- [ ] **Production Environment Safety:** Verify `ENVIRONMENT=production`, `ALLOW_DEFAULT_CREDENTIALS=false`, `ALLOW_COUNTER_OVERRIDE=false`, `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`, unique `INITIAL_ADMIN_USERNAME`/`INITIAL_ADMIN_PIN`, **single-worker Uvicorn** (`ws_mode: in_memory_single_worker`).
- [ ] **Physical Device Acceptance (`NOT TESTED` in container):** Complete all applicable devices in [device_acceptance_matrix.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/device_acceptance_matrix.md) (iPhone Safari, Android Chrome/Samsung Internet, USB/Bluetooth wand at counters, supermarket aisle Wi-Fi & lighting).
- [ ] **Store Pilot Setup Complete:** Curated pilot SKUs loaded, 2–3 active counters configured, named staff accounts provisioned, tabletop Demo-Pilot signs placed ([store_setup_checklist.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/store_setup_checklist.md)).

## Final Pre-Open Sign-Off

| Role | Name | Decision (`GO` / `NO-GO`) | Date & Notes |
|---|---|---|---|
| Technical / Engineering Owner | *(Pending)* | **NO-GO (until Section B checked)** | Pending PG staging, backups & real-device sign-off |
| Store Operations Lead | *(Pending)* | **PENDING** | Pending staff briefing & tabletop signage |
