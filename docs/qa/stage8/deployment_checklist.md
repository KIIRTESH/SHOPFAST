# SHOPFAST — Stage 8 Deployment Checklist (Render + External PostgreSQL)

> Review before committing/pushing `feat/counter-authority-sync` (`main` auto-deploys to Render).

## 1. `render.yaml` & Process Configuration Review

- **Build command:** `pip install -r requirements.txt` — matches pinned dependencies cleanly (note `.venv` uses Python 3.12; `render.yaml` specifies `PYTHON_VERSION=3.11.9`).
- **Start command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --app-dir backend` — **1 worker**, which is required on Render Free (`0$`) and matches `ws_mode: "in_memory_single_worker"`. Do **not** add `--workers > 1` without first deploying Redis Pub/Sub or PostgreSQL `LISTEN`/`NOTIFY` for cross-worker WebSocket broadcasts.
- **Health check:** `healthCheckPath: /health` probes DB readiness and returns `503` on initialization failure or DB outage (`_sanitize_error_message` masks DSN credentials).
- **Pre-deploy gate:** `autoDeployTrigger: checksPass` pairs with [.github/workflows/ci.yml](file:///home/kiirtesh/SHOPFAST/shopfast/.github/workflows/ci.yml). Verify GitHub branch protection on `main` requires the `Backend tests & frontend syntax` check and PR review.

## 2. Production Environment Variables Checklist (Render Dashboard)

- [ ] `ENVIRONMENT=production`
- [ ] `DEBUG=false` (code also forces `False` in `production`)
- [ ] `ALLOW_DEFAULT_CREDENTIALS=false`
- [ ] `ALLOW_COUNTER_OVERRIDE=false` (code enforces `False` in `production`)
- [ ] `DATABASE_URL=<External Managed PostgreSQL URI with ?sslmode=require>` (use Neon or paid Render Postgres; avoid Render Free Postgres due to 30-day expiry)
- [ ] `INITIAL_ADMIN_USERNAME=<store_admin_username>`
- [ ] `INITIAL_ADMIN_PIN=<strong_8+_char_credential>`
- [ ] `CORS_ORIGINS=https://shopfast-wx6m.onrender.com` (exact origin)

## 3. Pre-Deploy Go / No-Go Gates

1. Staging PostgreSQL runbook in [postgresql_verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/postgresql_verification.md) passes **all 171+ tests** with zero `DataError` or migration errors.
2. Owner executes [manual_device_testing.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/manual_device_testing.md) on real iPhone Safari + Android Chrome + barcode wand.
3. `.gitignore` verified: no `.env`, `*.db`, or credential files staged in `git status`.
4. Smoke-check `/health` (`200`, `database: connected`), `/health/live`, `/shop`, `/staff`, `/admin` after Render deploy, and sign in immediately with `INITIAL_ADMIN_USERNAME` + rotate or provision named staff accounts via Admin Portal.
