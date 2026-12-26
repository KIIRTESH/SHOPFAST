# Stage 10 WebSocket & Deployment Architecture Validation

Verified against [backend/app/main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py), [backend/app/services/websocket_manager.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/websocket_manager.py), [backend/app/api/v1/endpoints/ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py), [render.yaml](file:///home/kiirtesh/SHOPFAST/shopfast/render.yaml), and `.github/workflows/ci.yml`.

---

## 1. Deployment Configuration Audit

| Layer | Finding | Evidence | Status |
|---|---|---|---|
| **Single-Worker Production Enforce (`render.yaml`)** | `startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT --app-dir backend` runs **1 worker process** (`--workers` unset; default `WEB_CONCURRENCY=1`). | [render.yaml:10](file:///home/kiirtesh/SHOPFAST/shopfast/render.yaml#L10) | **`PASS`** |
| **Runtime Worker Guard (`main.py`)** | Added Stage 10 startup guard checking `WEB_CONCURRENCY`: logs explicit `SINGLE-WORKER WARNING` if configured `!= "1"` so accidental multi-worker launches fail visibly in logs. `/health` reports `"ws_mode": "in_memory_single_worker"`. | [main.py:130–136](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py#L130-L136) + Chrome acceptance JSON | **`PASS`** |
| **CI Auto-Deploy Gate** | `.github/workflows/ci.yml` executes JS syntax checks + `pytest -q` on PR/push to `main`; `render.yaml` specifies `autoDeployTrigger: checksPass` (manual GitHub branch protection on `main` must still be enabled in GitHub UI). | [.github/workflows/ci.yml](file:///home/kiirtesh/SHOPFAST/shopfast/.github/workflows/ci.yml), [render.yaml:13](file:///home/kiirtesh/SHOPFAST/shopfast/render.yaml#L13) | **`PASS`** |
| **Offline Vendor Asset Bundling** | `/static/vendor/html5-qrcode.min.js` served locally (`200 OK`); non-critical visual libraries (`qrcodejs`, `JsBarcode`, `confetti`) load with `defer` and graceful fallbacks. | Stage 8/10 Chrome tests | **`PASS`** |

---

## 2. WebSocket Delivery & Reconnect Validation

- **Why single worker stays mandatory today:** `ConnectionManager` maintains WebSocket sockets in process memory (`active_global_connections`, `active_counter_connections`, `active_order_connections`, `active_cart_connections`). Multi-worker HTTP requests handled by Worker A do **not** push events to sockets held on Worker B unless Redis Pub/Sub or PostgreSQL `LISTEN`/`NOTIFY` is introduced (kept out of scope per Stage 10 rules).
- **Single-worker live synchronization (`PASS` in Chrome `stage10_staging_acceptance.js`):**
  - Customer paid order `#FS-CC2192` -> pushed to Staff Counter `03` and Admin Overview.
  - Staff resolved discrepancy and cleared `#FS-CC2192` -> Customer mobile `390×844` transitioned live to green `VERIFIED & CLEARED FOR EXIT` without reload, and Admin KPI cards updated live (`VERIFIED TODAY: 1`, `DEMO PAYMENT VOLUME: ₹137.25`).
- **WebSocket disconnect & reload recovery (`PASS` in Chrome `stage10_staging_acceptance.js`):**
  - Closed active customer and admin WebSocket sockets via page evaluation, reloaded both apps, and confirmed full authoritative REST state recovery (`customerStateRecoveredOnReload: true`, `adminRecoveredOnReload: true`, `0` uncaught errors).
- **WS authorization & log redaction:** Unauthorized WS clients rejected cleanly (`1008`/policy violation) in backend tests; `uvicorn.access`/`error` `_TokenRedactionFilter` strips `?token=...` query parameters (`rawTokenLeakedInServerLog: false`).
