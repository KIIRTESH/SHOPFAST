import logging
import re
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.schema import CreateTable
from app.models.base import Base
from app.models.product import Product
from app.models.counter import Counter
from app.models.payment import Payment  # noqa: F401 - register payments table for create_all
from app.models.assignment_log import OrderAssignmentLog  # noqa: F401 - register audit log table
from app.models.shopping_session import ShoppingSession  # noqa: F401 - register shopping_sessions table
from app.models.staff_audit_log import StaffAuditLog  # noqa: F401 - register staff_audit_logs table
from app.models.inventory_audit_log import InventoryAuditLog  # noqa: F401 - register inventory_audit_logs table
from app.models.product_price_history import ProductPriceHistory  # noqa: F401 - register product_price_history table
from app.models.auth_rate_limit import AuthRateLimit  # noqa: F401 - register auth_rate_limits table
from app.models.user import User
from app.core.auth import create_pin_hash
from app.core.config import settings
from app.db.session import engine

logger = logging.getLogger("fastshop.init_db")

SEED_PRODUCTS = [
    # Primary catalog products (Requirements 1 & 6) - 100 units initial stock
    {"barcode": "8901719128608", "name": "Parle-G Royale", "price": 25.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Biscuits", "icon": "🍪"},
    {"barcode": "8901063029255", "name": "JimJam", "price": 20.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Biscuits", "icon": "🍪"},
    {"barcode": "8901571005666", "name": "Sensodyne", "price": 245.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Personal Care", "icon": "🪥"},
    {"barcode": "8907611023454", "name": "Paan Churi", "price": 150.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Snacks", "icon": "🍃"},
    {"barcode": "8909106022645", "name": "Lux Soap", "price": 70.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Personal Care", "icon": "🧼"},
    {"barcode": "8906006787377", "name": "Vinegar", "price": 30.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Household", "icon": "🍾"},

    # Extended store items
    {"barcode": "8901058003765", "name": "Maggi 2-Minute Noodles", "price": 56.0, "stock_qty": 150, "initial_stock_qty": 150, "category": "Instant Food", "icon": "🍜"},
    {"barcode": "8901063065406", "name": "Britannia Good Day Biscuits", "price": 40.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Biscuits", "icon": "🍪"},
    {"barcode": "8901030810536", "name": "Surf Excel Matic", "price": 210.0, "stock_qty": 80, "initial_stock_qty": 80, "category": "Household", "icon": "🧺"},
    {"barcode": "8902519009807", "name": "Classmate Notebook", "price": 35.0, "stock_qty": 50, "initial_stock_qty": 50, "category": "Stationery", "icon": "📓"},
    {"barcode": "890103038384", "name": "Amul Taaza Milk 1L", "price": 68.0, "stock_qty": 100, "initial_stock_qty": 100, "category": "Dairy", "icon": "🥛"},
    {"barcode": "890171912401", "name": "Britannia Whole Wheat Bread", "price": 45.0, "stock_qty": 80, "initial_stock_qty": 80, "category": "Bakery", "icon": "🍞"},
    {"barcode": "544900000099", "name": "Coca-Cola Zero 750ml", "price": 40.0, "stock_qty": 60, "initial_stock_qty": 60, "category": "Beverage", "icon": "🥤"},
    {"barcode": "890149110183", "name": "Lay's India's Magic Masala", "price": 30.0, "stock_qty": 120, "initial_stock_qty": 120, "category": "Snacks", "icon": "🥔"},
    {"barcode": "890106301201", "name": "Tropicana Orange Juice 1L", "price": 95.0, "stock_qty": 40, "initial_stock_qty": 40, "category": "Beverage", "icon": "🍊"},
    {"barcode": "762220172584", "name": "Cadbury Oreo Vanilla 120g", "price": 50.0, "stock_qty": 90, "initial_stock_qty": 90, "category": "Biscuits", "icon": "🍪"},
    {"barcode": "890105885264", "name": "Maggi 2-Minute Noodles (4-Pack)", "price": 56.0, "stock_qty": 150, "initial_stock_qty": 150, "category": "Instant Food", "icon": "🍜"},
    {"barcode": "890103035821", "name": "Nescafe Classic Coffee 50g", "price": 180.0, "stock_qty": 35, "initial_stock_qty": 35, "category": "Beverage", "icon": "☕"},
    {"barcode": "7622201412389", "name": "Cadbury Dairy Milk Silk 150g", "price": 175.0, "stock_qty": 65, "initial_stock_qty": 65, "category": "Chocolates", "icon": "🍫"},
    {"barcode": "9002490100070", "name": "Red Bull Energy Drink 250ml", "price": 125.0, "stock_qty": 75, "initial_stock_qty": 75, "category": "Beverage", "icon": "⚡"},
    {"barcode": "8901396388431", "name": "Dettol Original Bathing Soap", "price": 45.0, "stock_qty": 110, "initial_stock_qty": 110, "category": "Personal Care", "icon": "🧼"},
    {"barcode": "8901314010529", "name": "Colgate MaxFresh Toothpaste", "price": 98.0, "stock_qty": 85, "initial_stock_qty": 85, "category": "Personal Care", "icon": "🪥"},
    {"barcode": "8901499008502", "name": "Doritos Cheese Supreme Nachos", "price": 50.0, "stock_qty": 90, "initial_stock_qty": 90, "category": "Snacks", "icon": "🧀"},
]

SEED_COUNTERS = [
    {"counter_number": "01", "name": "Checkout Register 01", "is_express": False, "avg_scan_speed_factor": 1.0},
    {"counter_number": "02", "name": "Checkout Register 02", "is_express": False, "avg_scan_speed_factor": 1.1},
    {"counter_number": "03", "name": "Express Lane 03 (<= 5 Items)", "is_express": True, "avg_scan_speed_factor": 1.4},
    {"counter_number": "04", "name": "Checkout Register 04", "is_express": False, "avg_scan_speed_factor": 0.95},
    {"counter_number": "07", "name": "Fast-Track Counter 07", "is_express": True, "avg_scan_speed_factor": 1.3},
]

# Admin staff accounts — one per counter. Store Administrator operates store-wide.
SEED_ADMIN_USERS = [
    {"username": "admin3", "display_name": "Admin Station", "pin": "333333", "role": "admin", "counter_number": "03"},
    {"username": "admin", "display_name": "Store Administrator", "pin": "1234", "role": "store_admin", "counter_number": None},
    {"username": "staff01", "display_name": "Counter 01 Staff", "pin": "1234", "role": "admin", "counter_number": "01"},
    {"username": "staff02", "display_name": "Counter 02 Staff", "pin": "1234", "role": "admin", "counter_number": "02"},
    {"username": "staff03", "display_name": "Counter 03 Staff", "pin": "1234", "role": "admin", "counter_number": "03"},
    {"username": "staff04", "display_name": "Counter 04 Staff", "pin": "1234", "role": "admin", "counter_number": "04"},
    {"username": "staff07", "display_name": "Counter 07 Staff", "pin": "1234", "role": "admin", "counter_number": "07"},
]

# Demo customer accounts — PIN: 1234 (guests are created uniquely per session in /auth/guest)
SEED_CUSTOMER_USERS = [
    {"username": "customer", "display_name": "Demo Shopper", "pin": "1234"},
    {"username": "customer01", "display_name": "Test Customer", "pin": "1234"},
]


from contextlib import asynccontextmanager


@asynccontextmanager
async def _pg_startup_lock():
    """Serialize concurrent worker schema migrations/seeding on PostgreSQL."""
    from sqlalchemy import text
    is_pg = "postgres" in engine.dialect.name.lower()
    if settings.ENVIRONMENT.lower() in ("production", "prod") and not is_pg:
        logger.warning("PRODUCTION WARNING: init_db running on non-PostgreSQL backend.")
    pg_lock_conn = None
    if is_pg:
        pg_lock_conn = await engine.connect()
        await pg_lock_conn.execute(text("SELECT pg_advisory_lock(73019499)"))
    try:
        yield
    finally:
        if pg_lock_conn is not None:
            try:
                await pg_lock_conn.execute(text("SELECT pg_advisory_unlock(73019499)"))
            finally:
                await pg_lock_conn.close()


async def init_db(reset_stock: bool = False):
    """Initializes database schema, applies safe migrations, and seeds reference data."""
    from sqlalchemy import text, inspect

    async with _pg_startup_lock():
        async with engine.begin() as conn:
            is_sqlite = "sqlite" in engine.dialect.name.lower()
            if is_sqlite:
                try:
                    await conn.execute(text("PRAGMA journal_mode=WAL;"))
                    await conn.execute(text("PRAGMA synchronous=NORMAL;"))
                    await conn.execute(text("PRAGMA busy_timeout=30000;"))
                except Exception as pe:
                    logger.debug(f"SQLite PRAGMA note: {pe}")

            await conn.run_sync(Base.metadata.create_all)

            # Inspect existing columns first so PostgreSQL never hits an aborted transaction on redundant ALTER TABLE
            def _get_existing_columns(sync_conn):
                insp = inspect(sync_conn)
                result = {}
                for tbl in ("products", "orders", "order_items", "counters", "users", "carts", "inventory_audit_logs"):
                    if insp.has_table(tbl):
                        result[tbl] = {col["name"] for col in insp.get_columns(tbl)}
                    else:
                        result[tbl] = set()
                return result

            existing_cols = await conn.run_sync(_get_existing_columns)
            ts_type = "TIMESTAMP" if not is_sqlite else "TEXT"
            fk_clause = "" if is_sqlite else " REFERENCES users(id) ON DELETE SET NULL"
            column_migrations = [
                ("products", "description", "ALTER TABLE products ADD COLUMN description VARCHAR(500) DEFAULT NULL"),
                ("products", "category", "ALTER TABLE products ADD COLUMN category VARCHAR(100) DEFAULT 'General'"),
                ("products", "icon", "ALTER TABLE products ADD COLUMN icon VARCHAR(32) DEFAULT '📦'"),
                ("products", "initial_stock_qty", "ALTER TABLE products ADD COLUMN initial_stock_qty INTEGER DEFAULT 100"),
                ("products", "is_active", "ALTER TABLE products ADD COLUMN is_active BOOLEAN DEFAULT TRUE"),
                ("orders", "verification_status", "ALTER TABLE orders ADD COLUMN verification_status VARCHAR(32) DEFAULT 'PENDING'"),
                ("orders", "verification_duration_seconds", "ALTER TABLE orders ADD COLUMN verification_duration_seconds INTEGER DEFAULT NULL"),
                ("orders", "verified_at", f"ALTER TABLE orders ADD COLUMN verified_at {ts_type} DEFAULT NULL"),
                ("order_items", "verified_quantity", "ALTER TABLE order_items ADD COLUMN verified_quantity INTEGER DEFAULT 0"),
                ("orders", "user_id", f"ALTER TABLE orders ADD COLUMN user_id INTEGER{fk_clause}"),
                ("orders", "idempotency_key", "ALTER TABLE orders ADD COLUMN idempotency_key VARCHAR(64) DEFAULT NULL"),
                ("orders", "payment_mode", "ALTER TABLE orders ADD COLUMN payment_mode VARCHAR(16) DEFAULT 'DEMO'"),
                ("orders", "payment_reference", "ALTER TABLE orders ADD COLUMN payment_reference VARCHAR(64) DEFAULT NULL"),
                ("orders", "assigned_at", f"ALTER TABLE orders ADD COLUMN assigned_at {ts_type} DEFAULT NULL"),
                ("orders", "accepted_at", f"ALTER TABLE orders ADD COLUMN accepted_at {ts_type} DEFAULT NULL"),
                ("orders", "accepted_by_username", "ALTER TABLE orders ADD COLUMN accepted_by_username VARCHAR(64) DEFAULT NULL"),
                ("orders", "verification_started_at", f"ALTER TABLE orders ADD COLUMN verification_started_at {ts_type} DEFAULT NULL"),
                ("orders", "verified_by_username", "ALTER TABLE orders ADD COLUMN verified_by_username VARCHAR(64) DEFAULT NULL"),
                ("orders", "stock_reserved_at", f"ALTER TABLE orders ADD COLUMN stock_reserved_at {ts_type} DEFAULT NULL"),
                ("orders", "reservation_expires_at", f"ALTER TABLE orders ADD COLUMN reservation_expires_at {ts_type} DEFAULT NULL"),
                ("orders", "stock_released_at", f"ALTER TABLE orders ADD COLUMN stock_released_at {ts_type} DEFAULT NULL"),
                ("orders", "assignment_reason", "ALTER TABLE orders ADD COLUMN assignment_reason VARCHAR(255) DEFAULT NULL"),
                ("counters", "operational_status", "ALTER TABLE counters ADD COLUMN operational_status VARCHAR(24) DEFAULT 'ACTIVE'"),
                ("counters", "max_active_orders", "ALTER TABLE counters ADD COLUMN max_active_orders INTEGER DEFAULT 15"),
                ("counters", "last_activity_at", f"ALTER TABLE counters ADD COLUMN last_activity_at {ts_type} DEFAULT NULL"),
                ("users", "availability_status", "ALTER TABLE users ADD COLUMN availability_status VARCHAR(24) DEFAULT 'AVAILABLE'"),
                ("users", "last_seen_at", f"ALTER TABLE users ADD COLUMN last_seen_at {ts_type} DEFAULT NULL"),
                ("users", "email", "ALTER TABLE users ADD COLUMN email VARCHAR(255) DEFAULT NULL"),
                ("users", "phone", "ALTER TABLE users ADD COLUMN phone VARCHAR(32) DEFAULT NULL"),
                ("users", "is_guest", "ALTER TABLE users ADD COLUMN is_guest BOOLEAN DEFAULT FALSE"),
                ("carts", "user_id", f"ALTER TABLE carts ADD COLUMN user_id INTEGER{fk_clause}"),
                ("carts", "shopping_session_id", "ALTER TABLE carts ADD COLUMN shopping_session_id INTEGER DEFAULT NULL"),
                ("inventory_audit_logs", "movement_type", "ALTER TABLE inventory_audit_logs ADD COLUMN movement_type VARCHAR(32) DEFAULT 'MANUAL_ADJUSTMENT'"),
                ("inventory_audit_logs", "order_number", "ALTER TABLE inventory_audit_logs ADD COLUMN order_number VARCHAR(32) DEFAULT NULL"),
                ("inventory_audit_logs", "idempotency_key", "ALTER TABLE inventory_audit_logs ADD COLUMN idempotency_key VARCHAR(64) DEFAULT NULL"),
            ]
            for tbl, col, stmt in column_migrations:
                if col in existing_cols.get(tbl, set()):
                    continue
                try:
                    async with conn.begin_nested():
                        await conn.execute(text(stmt))
                except Exception as e:
                    logger.debug(f"Migration note for {tbl}.{col}: {e}")

            # Backfill guest flag & cart ownership on upgraded databases (idempotent)
            try:
                async with conn.begin_nested():
                    await conn.execute(text("UPDATE users SET is_guest = TRUE WHERE (username = 'guest' OR username LIKE 'guest_%') AND (is_guest = FALSE OR is_guest IS NULL)"))
            except Exception as e:
                logger.debug(f"Guest backfill note: {e}")

            # Case-insensitive partial unique index for active registered email (allows multiple NULL/guest rows)
            try:
                async with conn.begin_nested():
                    dup_check = await conn.execute(text(
                        "SELECT LOWER(email), COUNT(*) FROM users "
                        "WHERE email IS NOT NULL AND TRIM(email) != '' AND is_active = TRUE AND is_guest = FALSE "
                        "GROUP BY LOWER(email) HAVING COUNT(*) > 1"
                    )) if not is_sqlite else await conn.execute(text(
                        "SELECT LOWER(email), COUNT(*) FROM users "
                        "WHERE email IS NOT NULL AND TRIM(email) != '' AND is_active = 1 AND is_guest = 0 "
                        "GROUP BY LOWER(email) HAVING COUNT(*) > 1"
                    ))
                    dups = dup_check.fetchall()
                    if dups:
                        logger.warning(f"Skipping uq_users_active_registered_email_lower index; duplicate active emails exist: {[d[0] for d in dups]}")
                    else:
                        where_clause = (
                            "WHERE email IS NOT NULL AND TRIM(email) != '' AND is_active = TRUE AND is_guest = FALSE"
                            if not is_sqlite else
                            "WHERE email IS NOT NULL AND TRIM(email) != '' AND is_active = 1 AND is_guest = 0"
                        )
                        await conn.execute(text(
                            f"CREATE UNIQUE INDEX IF NOT EXISTS uq_users_active_registered_email_lower "
                            f"ON users (LOWER(email)) {where_clause}"
                        ))
            except Exception as e:
                logger.warning(f"Email partial unique index note: {e}")

            # Unique index for non-null stock adjustment idempotency keys (prevents duplicate movements on retries)
            try:
                async with conn.begin_nested():
                    await conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_audit_idempotency_key "
                        "ON inventory_audit_logs (idempotency_key) WHERE idempotency_key IS NOT NULL"
                    ))
            except Exception as e:
                logger.warning(f"Inventory audit idempotency index note: {e}")

            # Non-destructive PostgreSQL migration: upgrade legacy FLOAT monetary columns to NUMERIC(12, 2)
            money_columns_map = {
                "products": ("price",),
                "cart_items": ("unit_price",),
                "orders": ("subtotal", "tax_amount", "discount_amount", "total_amount"),
                "order_items": ("unit_price", "total_price"),
                "payments": ("amount",),
                "product_price_history": ("previous_price", "new_price"),
            }
            if not is_sqlite:
                def _find_pg_float_cols(sync_conn):
                    insp = inspect(sync_conn)
                    upgrades = []
                    for tbl_name, mcols in money_columns_map.items():
                        if not insp.has_table(tbl_name):
                            continue
                        for cinfo in insp.get_columns(tbl_name):
                            t_upper = str(cinfo.get("type", "")).upper()
                            if cinfo["name"] in mcols and ("FLOAT" in t_upper or "DOUBLE" in t_upper or "REAL" in t_upper):
                                upgrades.append((tbl_name, cinfo["name"]))
                    return upgrades

                for tbl_name, col_name in await conn.run_sync(_find_pg_float_cols):
                    try:
                        async with conn.begin_nested():
                            await conn.execute(text(
                                f'ALTER TABLE "{tbl_name}" ALTER COLUMN "{col_name}" '
                                f'TYPE NUMERIC(12, 2) USING ROUND(COALESCE("{col_name}", 0)::numeric, 2)'
                            ))
                    except Exception as e:
                        logger.warning(f"PG monetary column migration note for {tbl_name}.{col_name}: {e}")

        # Non-destructive SQLite migration: rebuild legacy FLOAT monetary tables cleanly under PRAGMA foreign_keys=OFF
        if is_sqlite:
            money_columns_map = {
                "products": ("price",),
                "cart_items": ("unit_price",),
                "orders": ("subtotal", "tax_amount", "discount_amount", "total_amount"),
                "order_items": ("unit_price", "total_price"),
                "payments": ("amount",),
                "product_price_history": ("previous_price", "new_price"),
            }
            def _migrate_sqlite_float_tables(sync_conn):
                insp = inspect(sync_conn)
                to_rebuild = []
                for tbl_name, mcols in money_columns_map.items():
                    if not insp.has_table(tbl_name):
                        continue
                    cols_meta = insp.get_columns(tbl_name)
                    if any(
                        c["name"] in mcols and any(tok in str(c.get("type", "")).upper() for tok in ("FLOAT", "REAL", "DOUBLE"))
                        for c in cols_meta
                    ):
                        to_rebuild.append((tbl_name, {c["name"] for c in cols_meta}, set(mcols)))
                if not to_rebuild:
                    return

                has_seq = bool(
                    sync_conn.exec_driver_sql(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
                    ).fetchone()
                )
                sync_conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
                sync_conn.exec_driver_sql("BEGIN IMMEDIATE")
                try:
                    for tbl_name, actual_cols, mcols in to_rebuild:
                        orm_tbl = Base.metadata.tables.get(tbl_name)
                        if orm_tbl is None:
                            continue
                        common_cols = [c.name for c in orm_tbl.columns if c.name in actual_cols]
                        if not common_cols:
                            continue
                        tmp_name = f"{tbl_name}__mig_new"
                        sync_conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{tmp_name}"')
                        ddl = str(CreateTable(orm_tbl).compile(sync_conn)).lstrip()
                        tmp_ddl = re.sub(
                            r'^(CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)(?:"' + re.escape(tbl_name) + r'"|' + re.escape(tbl_name) + r')\b',
                            rf'\1"{tmp_name}"',
                            ddl,
                            count=1,
                        )
                        sync_conn.exec_driver_sql(tmp_ddl)
                        cols_sql = ", ".join(f'"{c}"' for c in common_cols)
                        select_sql = ", ".join(
                            (
                                f'COALESCE(ROUND(CAST("{c}" AS REAL), 2), 0)'
                                if (c in mcols and not orm_tbl.c[c].nullable)
                                else (f'ROUND(CAST("{c}" AS REAL), 2)' if c in mcols else f'"{c}"')
                            )
                            for c in common_cols
                        )
                        sync_conn.exec_driver_sql(f'INSERT INTO "{tmp_name}" ({cols_sql}) SELECT {select_sql} FROM "{tbl_name}"')

                        saved_seq = None
                        if has_seq:
                            seq_row = sync_conn.exec_driver_sql(
                                "SELECT seq FROM sqlite_sequence WHERE name = ?", (tbl_name,)
                            ).fetchone()
                            if seq_row:
                                saved_seq = seq_row[0]

                        sync_conn.exec_driver_sql(f'DROP TABLE "{tbl_name}"')
                        sync_conn.exec_driver_sql(f'ALTER TABLE "{tmp_name}" RENAME TO "{tbl_name}"')
                        if has_seq and saved_seq is not None:
                            sync_conn.exec_driver_sql("DELETE FROM sqlite_sequence WHERE name IN (?, ?)", (tbl_name, tmp_name))
                            sync_conn.exec_driver_sql("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (tbl_name, saved_seq))

                        for idx in orm_tbl.indexes:
                            if idx.unique and len(idx.columns) > 0:
                                idx_col_names = [col.name for col in idx.columns]
                                if all(col in actual_cols for col in idx_col_names):
                                    non_null_cond = " AND ".join(f'"{c}" IS NOT NULL' for c in idx_col_names)
                                    group_cols = ", ".join(f'"{c}"' for c in idx_col_names)
                                    has_dup = sync_conn.exec_driver_sql(
                                        f'SELECT 1 FROM "{tbl_name}" WHERE {non_null_cond} '
                                        f'GROUP BY {group_cols} HAVING COUNT(*) > 1 LIMIT 1'
                                    ).fetchone()
                                    if has_dup:
                                        logger.warning(
                                            f"Legacy duplicates exist in {tbl_name}({group_cols}); "
                                            f"preserving rows with non-unique index {idx.name}."
                                        )
                                        sync_conn.exec_driver_sql(
                                            f'CREATE INDEX IF NOT EXISTS "{idx.name}" ON "{tbl_name}" ({group_cols})'
                                        )
                                        continue
                            idx.create(sync_conn, checkfirst=True)
                    sync_conn.exec_driver_sql("COMMIT")
                except Exception:
                    sync_conn.exec_driver_sql("ROLLBACK")
                    raise
                finally:
                    sync_conn.exec_driver_sql("PRAGMA foreign_keys = ON")

            async with engine.connect() as mig_conn:
                ac_conn = await mig_conn.execution_options(isolation_level="AUTOCOMMIT")
                await ac_conn.run_sync(_migrate_sqlite_float_tables)

        async with AsyncSession(engine) as session:
            # Upsert products
            for p in SEED_PRODUCTS:
                res = await session.execute(select(Product).where(Product.barcode == p["barcode"]))
                existing = res.scalars().first()
                if not existing:
                    session.add(Product(**p))
                elif reset_stock:
                    # Preserve admin edits (price/name/category/icon/is_active) across restarts;
                    # only reset stock quantities when test fixtures explicitly request reset_stock=True.
                    existing.stock_qty = p.get("stock_qty", 100)

            # Upsert counters
            for c in SEED_COUNTERS:
                res = await session.execute(select(Counter).where(Counter.counter_number == c["counter_number"]))
                if not res.scalars().first():
                    session.add(Counter(**c))

            # Seed/update admin staff accounts
            if settings.should_seed_demo_accounts:
                for staff in SEED_ADMIN_USERS:
                    res = await session.execute(select(User).where(User.username == staff["username"]))
                    existing_user = res.scalars().first()
                    staff_role = staff.get("role", "admin")
                    if not existing_user:
                        pin_hash, pin_salt = create_pin_hash(staff["pin"])
                        session.add(User(
                            username=staff["username"],
                            display_name=staff["display_name"],
                            pin_hash=pin_hash,
                            pin_salt=pin_salt,
                            role=staff_role,
                            counter_number=staff["counter_number"],
                            is_active=True,
                        ))
                        logger.info(f"Seeded admin user: {staff['username']} → Counter {staff['counter_number']} (role: {staff_role})")
                    else:
                        # Do NOT overwrite existing admin/staff fields (PIN, role, counter, display name, active status) on restart.
                        logger.info(f"Verified admin user account exists: {staff['username']} (role: {existing_user.role})")
            elif settings.INITIAL_ADMIN_USERNAME and settings.INITIAL_ADMIN_PIN:
                # Secure initial store admin provisioning for production environments
                res = await session.execute(select(User).where(User.username == settings.INITIAL_ADMIN_USERNAME))
                if not res.scalars().first():
                    pin_hash, pin_salt = create_pin_hash(settings.INITIAL_ADMIN_PIN)
                    session.add(User(
                        username=settings.INITIAL_ADMIN_USERNAME,
                        display_name="Store Administrator",
                        pin_hash=pin_hash,
                        pin_salt=pin_salt,
                        role="store_admin",
                        counter_number=None,
                        is_active=True,
                    ))
                    logger.info(f"Provisioned initial production store admin: {settings.INITIAL_ADMIN_USERNAME}")
            else:
                # Production environment: Verify whether an admin exists, warn if unconfigured
                res = await session.execute(select(User).where(User.role.in_(["store_admin", "admin"])))
                if not res.scalars().first():
                    logger.warning(
                        "PRODUCTION SECURITY NOTE: No admin accounts seeded with default credentials. "
                        "Configure INITIAL_ADMIN_USERNAME and INITIAL_ADMIN_PIN in your environment."
                    )

            # Seed demo customer accounts
            if settings.should_seed_demo_accounts:
                for cust in SEED_CUSTOMER_USERS:
                    res = await session.execute(select(User).where(User.username == cust["username"]))
                    existing_cust = res.scalars().first()
                    if not existing_cust:
                        pin_hash, pin_salt = create_pin_hash(cust["pin"])
                        session.add(User(
                            username=cust["username"],
                            display_name=cust["display_name"],
                            pin_hash=pin_hash,
                            pin_salt=pin_salt,
                            role="customer",
                            is_active=True,
                        ))
                        logger.info(f"Seeded customer user: {cust['username']}")
                    elif reset_stock:
                        pin_hash, pin_salt = create_pin_hash(cust["pin"])
                        existing_cust.pin_hash = pin_hash
                        existing_cust.pin_salt = pin_salt
                        existing_cust.role = "customer"
                        existing_cust.is_active = True

            await session.commit()
            logger.info("Database seeding complete.")
