# SHOPFAST — PostgreSQL Backup, Recovery & Rollback Plan

> **Important Status Note:** **Automated backups are NOT currently configured or running** in this repository (`NOT TESTED`). Configure scheduled snapshots/dumps on your PostgreSQL provider before accepting live customer traffic.

---

## 1. Backup Schedule & Retention Targets

- **Managed provider PITR / snapshots (e.g., Neon / managed Postgres):** Enable continuous/hourly snapshots per tier; retain >= **7 days** (30 days preferred for retail audit/tax logs).
- **Logical daily dump (`pg_dump` custom format):** Automated daily off-host cron dump stored encrypted outside Render's ephemeral container filesystem.

```bash
# Daily encrypted-transport logical backup (store dumps in private bucket/vault, never Git)
pg_dump --format=custom --no-owner --no-privileges \
  --file="shopfast_$(date -u +%Y%m%dT%H%M%SZ).dump" \
  "$PG_READONLY_OR_BACKUP_DSN"
```

## 2. Mandatory Pre-Migration Backup Rule

Before **any** production deployment that alters database schema or runs `init_db()` / future Alembic migrations:
1. Take an on-demand snapshot / `pg_dump` immediately prior to rollout.
2. Confirm non-zero dump size and inspect table row counts (`users`, `products`, `orders`, `payments`, `inventory_audit_logs`, `product_price_history`).
3. **Never** run `DROP TABLE`, `TRUNCATE`, or `reset_stock=True` on production.

## 3. Restore & Verification Procedure (Test Monthly on Disposable DB)

```bash
# 1. Restore into a clean disposable verification/recovery database
createdb shopfast_restore_test
pg_restore --no-owner --no-privileges --dbname="postgresql://.../$RECOVERY_DB" shopfast_YYYYMMDD.dump

# 2. Verify row counts & ledger consistency
psql "$RECOVERY_DB" -c "
  SELECT
    (SELECT count(*) FROM users) AS users,
    (SELECT count(*) FROM products) AS products,
    (SELECT count(*) FROM orders) AS orders,
    (SELECT count(*) FROM payments) AS payments,
    (SELECT count(*) FROM inventory_audit_logs) AS audit_logs;
"
```

## 4. What To Do If a Backup or Migration Fails

- **If backup fails:** **ABORT** the schema migration / deploy; fix storage/credentials and complete a verified snapshot first.
- **If deploy migration fails mid-startup:** `_pg_startup_lock()` and `begin_nested()` savepoints isolate column failures; roll back application deployment to the previous working commit on Render and restore the pre-migration PostgreSQL snapshot into a fresh DB before switching `DATABASE_URL` if any partial state occurred.
