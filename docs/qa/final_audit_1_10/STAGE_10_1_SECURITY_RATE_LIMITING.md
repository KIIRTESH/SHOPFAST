# Stage 10.1 Security & Persistent Rate Limiting (`BUG-IND-008`)

---

## 1. Root Causes Identified

1. **In-Memory-Only Limiter ([auth.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/api/v1/endpoints/auth.py)):** Previously used `_LOGIN_FAILURES: Dict[Tuple[str, str], List[float]]`, which reset on every restart, did not share counters across workers, and never bounded dictionary growth.
2. **Unprotected Auth & Identity Endpoints:** `POST /auth/guest`, `POST /auth/register`, `POST /auth/change-pin`, `POST /staff/change-pin`, `POST /admin/change-pin`, `POST /customer/link-guest`, and `PATCH /customer/profile` email checks had no rate limits.
3. **Enumeration Vectors:** `/auth/register` leaked whether a colliding signup matched `username` or `email` (`"Username '...' is already taken."` vs `"An account with this email already exists."`), and `/auth/login` skipped `verify_pin()` when `user is None` (creating timing side channels).
4. **Shared Wi-Fi & Proxy Handling:** Naive `request.client.host` without `TRUSTED_PROXY_IPS` either breaks behind reverse proxies or (if `X-Forwarded-For` were blindly trusted) permits header spoofing to bypass all IP rate limits.

---

## 2. Implemented Fixes

### A. Persistent DB Store (`auth_rate_limits` Table)
- Added [AuthRateLimit](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/models/auth_rate_limit.py) (`scope`, SHA-256 `key_hash`, `attempt_count`, `window_started_at`, `expires_at`, `UniqueConstraint("scope", "key_hash")`). Raw emails, usernames, and client IPs are **not** stored plaintext in `auth_rate_limits`.
- Built shared limiter module [rate_limit.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/rate_limit.py):
  - **Concurrency Safe:** Serializes SQLite writes via per-event-loop `asyncio.Lock` and uses PostgreSQL `SELECT ... FOR UPDATE` + nested savepoint `IntegrityError` handling on concurrent inserts.
  - **HTTPException Rollback-Safe:** Writes failure buckets using an isolated session bound to the request's async engine so raising `HTTP 401/400/409` (which causes `get_db()` to rollback the request session) **never rolls back** recorded brute-force attempts.
  - **Bounded Table Growth:** Expired rows (`expires_at <= now`) reset inline on reuse and are pruned periodically in `prune_expired_rate_limits()` + `_orchestration_maintenance_loop()` ([main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py)), capped cleanly via `AUTH_RATE_LIMIT_MAX_ROWS`.

### B. Endpoints Protected & Shared Supermarket Wi-Fi Tolerances ([config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py))

| Endpoint | Scopes & Default Controls | Shared Wi-Fi / Security Balance |
|---|---|---|
| `POST /api/v1/auth/login` | `login_ip_user` (`15 / 120s`), `login_account` (`30 / 300s`), `login_ip` (`60 / 300s`) | Failure-only buckets (`429 Retry-After`); valid login clears `(ip, username)` typo bucket while preserving attacker IP/account shields; constant-time dummy PBKDF2 verify when user missing. |
| `POST /api/v1/auth/register` | `register_ip` (`25 / 300s`), `register_target` (`8 / 300s` per IP+username/email) | Shared NAT allows normal multi-shopper signups; bots and username/email enumeration hit `429`. Uniform `409` message (`"Unable to complete registration: username or email is already taken."`) hides whether username or email matched. |
| `POST /api/v1/auth/guest` | `guest_ip` (`40 / 60s`) | Permits walk-in store Wi-Fi guest bursts (~40/min per NAT IP) while blocking automated guest-account floods (`429 Retry-After`). |
| `POST /auth/change-pin`, `/staff/change-pin`, `/admin/change-pin` | `pin_verify` (`5 / 300s` per `user:{id}`) | Prevents offline/session-hijack brute-forcing of `current_pin`; resets on valid PIN. |
| `POST /customer/link-guest` (+ `guest_token` on `/register` & `/login`) | `link_guest` (`10 / 300s` failures per IP+user) | Prevents automated `guest_token` probing while allowing valid retries after accidental expiry (`401`). |
| `PATCH /customer/profile` (email conflicts) | `profile_email` (`10 / 300s` conflicts per `user:{id}`) | Throttles repeated conflicting email updates (`409` -> `429`). |

### C. Trusted Reverse-Proxy Validation & Production Guards
- Added `TRUSTED_PROXY_IPS` (default `[]`) in [config.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/config.py) validated as `ip_network` CIDRs. `extract_client_ip()` ([rate_limit.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/core/rate_limit.py)) ignores `X-Forwarded-For` / `X-Real-IP` unless peer host matches a configured trusted proxy CIDR, then strips trusted hops right-to-left to stop leftmost spoofing.
- `Settings.enforce_counter_override_policy()` forces `AUTH_RATE_LIMIT_ENABLED = True` whenever `ENVIRONMENT=production`; [main.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/app/main.py) `_ensure_single_worker()` continues rejecting `WEB_CONCURRENCY != 1`.

---

## 3. Test Evidence & Remaining Limitations

- **Verified Tests ([test_stage10_1_defect_closure.py](file:///home/kiirtesh/SHOPFAST/shopfast/backend/tests/test_stage10_1_defect_closure.py)):**
  - Spoofed `X-Forwarded-For` ignored by default (`429` still triggers); trusted proxy (`127.0.0.1` / `10.0.0.0/8`) right-to-left extraction handles multi-hop XFF safely.
  - Registration rate limits, uniform `409` message, cross-IP login protection persisting across fresh client sessions (restart persistence), expiry recovery, concurrent `asyncio.gather` guest flood enforcement (`5` `200` + `5` `429`), `/change-pin` lockout, and `/customer/link-guest` lockout all passed.
  - Legacy `test_s8_login_bruteforce_rate_limit_and_reset` passed untouched (`189 passed`).
- **Remaining Limitations:** Live PostgreSQL multi-worker row-lock contention (`with_for_update`) and real Render edge proxy CIDR extraction remain `NOT TESTED` locally until deployed to staging. Operators must set explicit `TRUSTED_PROXY_IPS` on Render/behind reverse proxies.
