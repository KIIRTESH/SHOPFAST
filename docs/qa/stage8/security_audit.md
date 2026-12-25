# SHOPFAST — Stage 8 Security Audit

> **Audited:** `auth.py`, `core/auth.py`, `ws.py`, `orders.py`, `payments.py`, `admin.py`, `customer.py`, `main.py`, `config.py`, `frontend/*.html`.

| Security Control | Finding / Verification Status | Status |
|---|---|---|
| **Password / PIN hashing** | `create_pin_hash()` uses PBKDF2-HMAC-SHA256 (`200,000` iterations) with per-user 16-byte random salt and `hmac.compare_digest()` constant-time check. | **PASS** |
| **Session token generation & expiry** | `secrets.token_hex(32)` (256-bit) stored in `user_sessions` (`SESSION_EXPIRE_HOURS = 168`), invalidated via `DELETE` on `/logout`. | **PASS** |
| **Brute-force PIN protection** | **Added in Stage 8:** `POST /api/v1/auth/login` limits consecutive failures to `15` per `120s` per `(client_ip, username)` → HTTP `429` (`Retry-After: 120`); clears on valid login. *(Note: per-worker in-memory; shared store needed if horizontally scaled.)* | **PASS** |
| **Session token storage in DB** | **Residual P2 hardening item:** `user_sessions.token` stores raw 64-hex token rather than SHA-256 hash. Low risk while DB dumps are protected; hashing tokens at rest recommended post-launch. | **OPEN (P2)** |
| **Role & portal isolation** | Strict `role` checks (`customer`, `staff`/`admin`, `store_admin`), `portal` mismatch blocked (`403`), `validate_counter_access()` enforces single assigned active counter for staff. | **PASS** |
| **Customer & Cart isolation** | Customers cannot read/modify/pay another user's cart (`403`) or order (`403`/`404`). Guest registration links strictly via valid `guest_token`. | **PASS** |
| **WebSocket authentication & leakage** | Anonymous rejected (`1008`) on `/ws/admin`, `/ws/counter/{n}`, `/ws/order/{n}`, `/ws/cart/{id}`, `/ws/store-overview`, `/ws`. `_TokenRedactionFilter` scrubs `?token=` from `uvicorn.access`/`error`. *(Long-term: short-lived ticket or header/cookie auth avoids WS URLs in browser history/proxies.)* | **PASS** |
| **HTTP security headers & HTTPS** | Added `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, alongside `X-Content-Type-Options: nosniff`, `Permissions-Policy: camera=*, microphone=(), geolocation=()`, `X-Request-ID`, and HTTPS 301 redirect in non-development mode. | **PASS** |
| **Production error & debug isolation** | `Settings` forces `DEBUG=False` & `ALLOW_COUNTER_OVERRIDE=False` when `ENVIRONMENT=production`; unhandled exceptions return sanitized `500 {"detail": "Internal server error.", "request_id": ...}` without stack traces or DB credentials. | **PASS** |
| **CSV injection & XSS** | CSV export prefixes `= + - @ \t \r` with `'` and excludes credentials; dynamic HTML in Admin/Staff/Toasts escapes via `escHtml()`. | **PASS** |
| **Demo seeding safety** | `should_seed_demo_accounts` defaults to `False` when `ENVIRONMENT=production`; `INITIAL_ADMIN_USERNAME`/`INITIAL_ADMIN_PIN` provision only if explicitly supplied via env vars. | **PASS** |
