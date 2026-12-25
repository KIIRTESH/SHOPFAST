# Remaining Risks & Mandatory Release Gates

**Current Audit Determination:** **`CONDITIONAL PASS`** (**`PASS FOR STAGING VALIDATION`**)  
**Pilot Status:** **`GATED`** — Do **not** launch an unattended or general retail pilot until every blocking gate below is closed and signed off.

---

## 1. Mandatory External Release Gates (Must Complete Before Pilot)

1. **Gate 1 — Disposable Staging PostgreSQL Verification (`NOT TESTED` Locally):**
   - Run double idempotent `init_db()` on a clean staging PostgreSQL instance (`sslmode=require`), inspect `\dt`, `\d orders`, and `\di+ uq_*`, verify zero datetime timezone conversion errors (`BUG-IND-011`), and run `pytest -q` (`185` tests) against staging PG.
2. **Gate 2 — PostgreSQL Backup & Restore Proof (`NOT TESTED` Locally):**
   - Verify managed PG automated backups/PITR and execute one clean `pg_dump --format=custom` -> `pg_restore` drill confirming intact orders, payments, inventory ledger, and price history.
3. **Gate 3 — Owner Git Review, CI & Render Production Hardening (`PENDING APPROVAL`):**
   - Review uncommitted changes on `feat/counter-authority-sync`, commit/merge with owner approval, ensure single-worker `render.yaml` deployment reaches `/health -> 200`, enable GitHub branch protection on `main`, and set production env vars:
     - `ENVIRONMENT=production`
     - `ALLOW_DEFAULT_CREDENTIALS=false`
     - `ALLOW_COUNTER_OVERRIDE=false`
     - `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`
     - `CORS_ORIGINS="<exact Render URL>"`
     - Strong non-default `INITIAL_ADMIN_USERNAME` / `INITIAL_ADMIN_PIN` + rotated staff PINs
4. **Gate 4 — Physical Hardware & Store Floor Acceptance (`NOT TESTED` Locally):**
   - Complete physical test sign-off on iPhone Safari (camera permissions, inline play, autofocus, optional `?decoder=wasm` test, background/lock recovery), Android Chrome & Samsung Internet, installed PWA mode, physical USB/Bluetooth HID scanners, store fluorescent glare, and Wi-Fi roaming resilience.

---

## 2. Documented Non-Blocking P2 / P3 Engineering Risks

| Risk ID | Area | Impact & Recommended Remediation |
|---|---|---|
| **BUG-IND-007 (Tax Policy Only)** | Tax Policy ([money.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/money.py)) | Stage 10.1 closed SQL `Float` storage (`MoneyNumeric` `NUMERIC(12,2)`) & UI odd-paisa splits. Flat `5%` demo GST + `₹15` promo (`is_tax_invoice=False`) must NOT be used as legal GST tax invoicing until per-SKU HSN tax metadata is configured with finance approval. |
| **BUG-IND-008 (Closed)** | Rate Limiting ([rate_limit.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/rate_limit.py)) | Closed in Stage 10.1 via persistent `auth_rate_limits` DB table & trusted-proxy IP extraction; configure `TRUSTED_PROXY_IPS` explicitly behind Render/reverse proxies. |
| **BUG-IND-009** | Query Token QR Fallback ([orders.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/orders.py)) | Remove deprecated `?token=` query parameter support on `/orders/{n}/qr-image` once all direct API clients send `Authorization: Bearer` headers. |
| **BUG-IND-010** | Demo Barcode Seed Data ([init_db.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/db/init_db.py)) | Replace the `10` non-GS1-checkdigit demo SKUs with curated printed retail barcodes before in-store scanner testing. |
| **BUG-IND-011** | Mixed Naive / TZ Datetimes ([base.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/base.py), [admin_service.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/admin_service.py)) | Standardize store-timezone UTC bounds in `get_analytics()` / `get_transactions()` instead of process-local `date.today()` and verify `TimestampMixin` on PostgreSQL. |
| **BUG-IND-013** | External CDN Visual Extras | `qrcodejs`, `jsbarcode`, `canvas-confetti`, Google Fonts, and opt-in `?decoder=wasm` fall back safely offline; host locally if strict zero-egress store firewall is enforced. |
