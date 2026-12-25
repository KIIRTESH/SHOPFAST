# Production Blockers & Conditions to Clear Before Supervised Pilot

**Final Independent Audit Gate:** **`CONDITIONAL PASS`**  
All known code-level P0/P1 defects in tested SQLite & headless Chromium environments are fixed and verified (`180 passed`, Chrome `0` errors / `0px` overflow / `adminXssBlocked: true` / `staffXssBlocked: true` / `multiWorkerRejected: true` / `0` monetary rounding diffs).

**SHOPFAST may proceed to staging validation immediately, and may open a single-store supervised pilot ONLY after clearing all four external blockers below:**

---

## Blocker 1 — Live PostgreSQL Validation (`NOT TESTED` Locally)
- **Why Blocking:** Zero PostgreSQL binaries (`psql`, `postgres`, `pg_dump`, `docker`) exist in this container. Partial unique index creation (`uq_users_active_registered_email_lower`, `uq_payments_order_simulated_success`, `uq_inventory_audit_idempotency_key`), `TIMESTAMPTZ` vs naive `DateTime` day filtering (`BUG-IND-011`), PG `with_for_update()` contention, advisory locks, and full pytest pass on real PostgreSQL remain unproven in execution.
- **Closure Criterion:** Execute [postgresql_and_migrations.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/final_audit_1_10/postgresql_and_migrations.md) against a **disposable staging PostgreSQL database**, inspect `\di+ uq_*`, run idempotent double `init_db()`, and achieve `180 passed` (`0` failed) on PG.

## Blocker 2 — Automated PostgreSQL Backup & Restore Proof (`NOT TESTED` Locally)
- **Why Blocking:** Only isolated SQLite `iterdump()` dump/restore passed; managed PG continuous PITR snapshots and `pg_dump --format=custom` -> `pg_restore` have not been tested against live PostgreSQL.
- **Closure Criterion:** Enable scheduled backups in the managed PostgreSQL dashboard and complete one verified restore into a clean recovery DB confirming intact `orders`, `payments`, `inventory_audit_logs`, and `product_price_history`.

## Blocker 3 — Production Host Deployment & Environment Configuration (`PENDING OWNER APPROVAL`)
- **Why Blocking:** Local fixes live uncommitted on `feat/counter-authority-sync`; production Render env must set explicit non-default pilot credentials and strict heartbeat gating.
- **Closure Criterion:**
  1. Owner reviews diff, commits/merges cleanly to `main`, confirms CI passes and single-worker Render deploy is `/health -> 200` (`ws_mode: in_memory_single_worker`).
  2. Set `ENVIRONMENT=production`, `ALLOW_DEFAULT_CREDENTIALS=false`, `ALLOW_COUNTER_OVERRIDE=false`, `REQUIRE_EXPLICIT_STAFF_HEARTBEAT=true`, `CORS_ORIGINS="https://shopfast-wx6m.onrender.com"`, non-default `INITIAL_ADMIN_USERNAME`/`INITIAL_ADMIN_PIN`, and curated GS1 pilot SKUs (replacing demo default `1234` staff PINs).
  3. Enable GitHub branch protection requiring CI checks on `main`.

## Blocker 4 — Physical Hardware & Real Store Environment Acceptance (`NOT TESTED` Locally)
- **Why Blocking:** Headless Linux Chromium checks cannot prove iOS WebKit camera behavior, Android ultra-wide autofocus, USB/Bluetooth HID keystroke buffering, fluorescent packaging glare, or aisle Wi-Fi handoffs.
- **Closure Criterion:** Sign off every applicable device check in [offline_and_scanner_audit.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/final_audit_1_10/offline_and_scanner_audit.md) with real devices on the pilot store floor before general shopper entry.
