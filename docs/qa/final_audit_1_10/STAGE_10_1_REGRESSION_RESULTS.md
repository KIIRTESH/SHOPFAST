# Stage 10.1 Regression & Browser Verification Results

All final test runs executed **after** the last code edit (`auth_rate_limit.py`, `rate_limit.py`, `money.py`, `config.py`, `init_db.py`, `main.py`, endpoints, services, models, schemas, `.env.example`, and `frontend/index.html`) against isolated temporary `/tmp/` SQLite databases.

---

## 1. Executed Test Commands & Observed Outputs

| Verification Check | Exact Command / Environment | Observed Output | Outcome |
|---|---|---|---|
| **TDD Red Run (Pre-Fix)** | `cd shopfast/backend && DATABASE_URL=sqlite+aiosqlite:////tmp/test_s101_red.db ENVIRONMENT=test ../.venv/bin/python -m pytest -q tests/test_stage10_1_defect_closure.py` | `4 failed, 5 warnings in 1.94s` | **`PASS` (TDD RED)** |
| **Stage 10.1 Closure Suite** | `cd shopfast/backend && DATABASE_URL=sqlite+aiosqlite:////tmp/test_s101_verify.db ENVIRONMENT=test ../.venv/bin/python -m pytest -q tests/test_stage10_1_defect_closure.py` | `4 passed, 5 warnings in 4.38s` | **`PASS`** |
| **Full Backend `pytest` Suite** | `cd shopfast/backend && DATABASE_URL=sqlite+aiosqlite:////tmp/test_full_s101.db ENVIRONMENT=test ../.venv/bin/python -m pytest -q` | **`189 passed, 25 warnings in 71.39s (0:01:11)`** (`0` failed, `0` skipped) | **`PASS` (SQLite)** |
| **Python Compile Check** | `../.venv/bin/python -m py_compile` across all modified `.py` files | Exit code `0` | **`PASS`** |
| **Frontend JS Syntax Check** | `node -e '... new vm.Script(...)'` across `frontend/{index,staff,admin}.html` | `index.html 4 inline scripts OK`, `staff.html 5 inline scripts OK`, `admin.html 3 inline scripts OK` (`12 / 12`) | **`PASS`** |
| **Headless Chromium E2E Audit** | `cd shopfast && node scanner-bench/final_audit_chrome.js` (`Chromium 161.0.8219.4`, temp DB `/tmp/shopfast_final_audit_e2e.db`, port `8034`) | `multiWorkerRejected: true`; `7` Customer + `3` Staff + `3` Admin viewports `0px` overflow; `adminXssBlocked: true`; `staffXssBlocked: true`; `unknownBarcodeHandled: true`; `manualEntryAddedParleG: true`; `scannerCleanedUpOnLeave: true`; `livePriceSyncedTo30: true`; `serializedQtyIs3: true`; `stalePendingOrderRecoveredAndPaid: true`; `demoReceiptTitleHonest: true`; `oddPaisaGstSplitExact: true`; `adminLogout` & `staffLogout` clean; `pageErrors: []` | **`PASS`** |
| **Live PostgreSQL & `pg_dump` Drill** | Checked local binaries (`psql`, `pg_dump`, `pg_restore`, `postgres`, `docker`) | None installed locally | **`NOT TESTED`** |
| **Physical Hardware (iOS / Android / HID)** | Real phone/scanner hardware unavailable locally | Synthetic fake-camera/emulation excluded from physical pass | **`NOT TESTED`** |

---

## 2. Independent Post-Fix Code Audit Checklist

- **Race conditions:** Concurrent guest floods (`asyncio.gather` x10 -> exact `5` `200` + `5` `429`), concurrent Decimal checkouts matching `Order` + `Payment`, and SQLite lock serialization across `auth_rate_limits`, `carts`, `payments`, and `orders` verified.
- **Backward compatibility:** Preserved existing duplicate-username `"already taken"` (`409`) expectation in `test_auth_regression_restoration.py`, `clear_login_rate_limits()` sync signature in `test_stage8`, and additive default schema fields (`tax_mode`, `is_tax_invoice`); all `185` existing tests passed without weakening any assertion.
- **Historical migrations:** Verified both `test_stage4_additive_migration_on_legacy_sqlite` (minimal legacy `orders`) and `test_bug_ind_007_historical_float_database_migration_preserves_records` (legacy `FLOAT` `products` + `orders` missing `description`, rebuilt to `NUMERIC(12,2)` with zero lost records).
- **UI states:** Verified `₹4.27` split renders `₹2.13` CGST + `₹2.14` SGST (`oddPaisaGstSplitExact: true`) and receipt title explicitly avoids claiming a statutory tax invoice (`demoReceiptTitleHonest: true`) in live Chromium.
