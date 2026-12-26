# WebSocket & Network Reliability Audit (Stages 1–10)

Audited across [websocket_manager.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/services/websocket_manager.py), [ws.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/ws.py), [main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py), [render.yaml](file:///home/kiirtesh/SHOPFAST/shopfast/render.yaml), and client reconnect logic in `frontend/{index,staff,admin}.html`.

---

## 1. Multi-Worker Rejection Fix (`BUG-IND-001`)

- **Prior Defect:** Stage 10 logged a non-fatal warning when `WEB_CONCURRENCY != "1"`, allowing Uvicorn multi-worker deployments to boot with broken process-local `ConnectionManager` rooms.
- **Remediation Applied:** `_ensure_single_worker()` in [main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) runs at module import AND inside `lifespan()`, raising `RuntimeError` whenever `WEB_CONCURRENCY` is non-numeric, `< 1`, or `> 1`.
- **Empirical Verification (`PASS`):**
  - `test_bug_ind_001_multiworker_web_concurrency_rejected` passed (`WEB_CONCURRENCY` = `"2"`, `"4"`, `"0"`, `"-1"`, `"abc"` rejected; `"1"` allowed).
  - Real Uvicorn subprocess boot with `WEB_CONCURRENCY=2` failed worker startup immediately with `RuntimeError: Single worker required` and refused to serve traffic (`multiWorkerRejected: true` in [final_audit_chrome_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/final_audit_1_10/final_audit_chrome_results.json)). Note: Uvicorn's `Multiprocess` supervisor exits with code `0` after catching worker `STARTUP_FAILURE` (`uvicorn` upstream behavior), though workers never bind or serve HTTP; `render.yaml` explicitly uses single-worker `uvicorn app.main:app --host 0.0.0.0 --port $PORT --app-dir backend`.

---

## 2. Single-Worker Sync, Reconnection & DB Authority

| Scenario | Evidence & Verified Behavior | Status |
|---|---|---|
| **Single-Worker 3-Role Synchronization** | Customer pays (`DEMO`) -> Staff counter WS & Admin WS receive events; Staff verifies & clears -> Customer Fast-Pass transitions to `VERIFIED & CLEARED` live and Admin Overview updates KPIs/volume (`1`, `₹137.25` in `stage10_acceptance_results.json`). | **`PASS`** |
| **Role & Channel Authorization** | `/ws/admin` (`store_admin` only), `/ws/counter/{n}` (counter staff or `store_admin`), `/ws/order/{n}` (owner/assigned staff/admin), `/ws/cart/{id}` (owner/admin), `/ws/store-overview` (authenticated only). Unauthorized attempts closed with `1008` policy violation (`test_priority_fixes.py`, `test_counter_isolation.py`). | **`PASS`** |
| **WS Disconnect / Network Loss Recovery** | Every mutation persists cleanly to SQLite/PG **before** broadcasting WS events. Killing WS sockets and reloading Customer, Staff, and Admin apps restores complete authoritative state via REST (`/customer/sessions/current`, `/carts/{id}`, `/orders/{n}`, `/staff/dashboard`, `/admin/analytics`). Verified in Chrome (`customerStateRecoveredOnReload: true`, `adminRecoveredOnReload: true`). | **`PASS`** |
| **Duplicate / Missing / Out-of-Order Events** | Client renders merge state idempotently by order number / cart state; REST reconciliation (`rehydrateCart()`, `startOrderClearPolling()`) guarantees convergence even when events arrive late, duplicate (`ORDER_CLEARED` + `ORDER_CLEARED_RELEASED`), or drop during cellular dead zones. | **`PASS`** |
| **Token Redaction in Logs** | `_TokenRedactionFilter` on `uvicorn.access`/`uvicorn.error` scrubs `?token=...`; zero raw tokens leaked in server logs across end-to-end tests (`rawTokenLeakedInServerLog: false`). | **`PASS`** |
