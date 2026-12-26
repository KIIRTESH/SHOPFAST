import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import Float, func, select

from app.core.config import Settings, settings
from app.db.session import async_session_maker
from app.main import app
from app.models.cart import CartItem
from app.models.order import Order, OrderItem
from app.models.payment import Payment
from app.models.product import Product
from app.models.product_price_history import ProductPriceHistory

REPO_ROOT = Path(__file__).resolve().parents[2]


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_bug_ind_008_guest_register_change_pin_link_and_restart_persistence(customer_auth_headers, admin_auth_headers):
    """BUG-IND-008: Persistent DB rate limiting must guard guest, register, cross-IP login, change-pin, link-guest, and trusted proxies."""
    from app.core.rate_limit import clear_all_rate_limits

    await clear_all_rate_limits()
    tag = uuid.uuid4().hex[:6]
    try:
        async with _client() as c:
            # 1. Guest creation limit enforced cleanly (tightened in test via Settings) & returns consistent 429
            with patch.object(settings, "AUTH_GUEST_IP_LIMIT", 4):
                for _ in range(4):
                    ok_g = await c.post("/api/v1/auth/guest")
                    assert ok_g.status_code == 200
                blocked_g = await c.post("/api/v1/auth/guest")
                assert blocked_g.status_code == 429
                assert "Retry-After" in blocked_g.headers

            # 2. Spoofed X-Forwarded-For header is IGNORED when TRUSTED_PROXY_IPS is empty -> same blocked IP still blocked
            with patch.object(settings, "AUTH_GUEST_IP_LIMIT", 4), patch.object(settings, "TRUSTED_PROXY_IPS", []):
                spoof = await c.post("/api/v1/auth/guest", headers={"X-Forwarded-For": "203.0.113.55"})
                assert spoof.status_code == 429

            # When proxy IP matches TRUSTED_PROXY_IPS (testclient client host "127.0.0.1"), real client IP is extracted right-to-left
            with patch.object(settings, "AUTH_GUEST_IP_LIMIT", 4), patch.object(settings, "TRUSTED_PROXY_IPS", ["127.0.0.1"]):
                real_proxied = await c.post("/api/v1/auth/guest", headers={"X-Forwarded-For": "198.51.100.42"})
                assert real_proxied.status_code == 200

            # Multi-hop XFF with forged leftmost entry ignores trusted internal proxy & spoofed left IP
            with patch.object(settings, "AUTH_GUEST_IP_LIMIT", 1), patch.object(settings, "TRUSTED_PROXY_IPS", ["127.0.0.1", "10.0.0.0/8"]):
                assert (await c.post("/api/v1/auth/guest", headers={"X-Forwarded-For": "203.0.113.99, 198.51.100.7, 10.1.2.3"})).status_code == 200
                # Changing only forged leftmost IP while keeping real hop 198.51.100.7 still hits limit!
                assert (await c.post("/api/v1/auth/guest", headers={"X-Forwarded-For": "192.0.2.88, 198.51.100.7, 10.1.2.3"})).status_code == 429

            # Production config invariant: cannot disable AUTH_RATE_LIMIT_ENABLED in production
            prod_cfg = Settings(ENVIRONMENT="production", AUTH_RATE_LIMIT_ENABLED=False)
            assert prod_cfg.AUTH_RATE_LIMIT_ENABLED is True

            # 3. Registration rate-limit + non-enumerating uniform 409 message for username/email conflicts
            await clear_all_rate_limits()
            u1 = f"s101u1_{tag}"
            u2 = f"s101u2_{tag}"
            e1 = f"s101_{tag}@example.com"
            r1 = await c.post("/api/v1/auth/register", json={"username": u1, "display_name": "U1", "pin": "1234", "email": e1})
            assert r1.status_code == 201
            dup_u = await c.post("/api/v1/auth/register", json={"username": u1, "display_name": "DupU", "pin": "1234"})
            dup_e = await c.post("/api/v1/auth/register", json={"username": u2, "display_name": "DupE", "pin": "1234", "email": e1})
            assert dup_u.status_code == 409 and dup_e.status_code == 409
            assert dup_u.json()["detail"] == dup_e.json()["detail"]

            with patch.object(settings, "AUTH_REGISTER_IP_LIMIT", 5):
                # 3 requests already recorded above in clean window -> 2 more allowed -> 6th hits 429
                assert (await c.post("/api/v1/auth/register", json={"username": f"r4_{tag}", "display_name": "R4", "pin": "1234"})).status_code == 201
                assert (await c.post("/api/v1/auth/register", json={"username": f"r5_{tag}", "display_name": "R5", "pin": "1234"})).status_code == 201
                blk_r = await c.post("/api/v1/auth/register", json={"username": f"r6_{tag}", "display_name": "R6", "pin": "1234"})
                assert blk_r.status_code == 429

            # 4. Persistence across app/worker boundary & cross-IP login protection + expiry recovery
            await clear_all_rate_limits()
            target_u = f"xip_{tag}"
            assert (await c.post("/api/v1/auth/register", json={"username": target_u, "display_name": "XIP", "pin": "4321"})).status_code == 201
            with patch.object(settings, "TRUSTED_PROXY_IPS", ["127.0.0.1"]), patch.object(settings, "AUTH_LOGIN_ACCOUNT_LIMIT", 6):
                # Attacker rotates 6 IPs trying wrong PINs against target_u
                for idx in range(6):
                    bad = await c.post(
                        "/api/v1/auth/login",
                        headers={"X-Forwarded-For": f"198.51.100.{10 + idx}"},
                        json={"username": target_u, "pin": "0000"},
                    )
                    assert bad.status_code == 401
                # Simulated worker restart via brand-new ASGI client -> DB limit still blocks 7th IP!
                async with _client() as c_restarted:
                    blk_xip = await c_restarted.post(
                        "/api/v1/auth/login",
                        headers={"X-Forwarded-For": "198.51.100.99"},
                        json={"username": target_u, "pin": "4321"},
                    )
                    assert blk_xip.status_code == 429

            # Expiry recovery: backdate expires_at -> legitimate login succeeds and expired rows prune
            from app.models.auth_rate_limit import AuthRateLimit
            past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10)
            async with async_session_maker() as db:
                rows = (await db.execute(select(AuthRateLimit))).scalars().all()
                for row in rows:
                    row.expires_at = past
                await db.commit()
            recovered = await c.post("/api/v1/auth/login", json={"username": target_u, "pin": "4321"})
            assert recovered.status_code == 200

            # 5. Sensitive change-pin & link-guest endpoints protected against brute-force
            await clear_all_rate_limits()
            u_tok = recovered.json()["token"]
            for _ in range(5):
                cp_bad = await c.post(
                    "/api/v1/auth/change-pin",
                    headers={"Authorization": f"Bearer {u_tok}"},
                    json={"current_pin": "9999", "new_pin": "5678"},
                )
                assert cp_bad.status_code == 400
            cp_blk = await c.post(
                "/api/v1/auth/change-pin",
                headers={"Authorization": f"Bearer {u_tok}"},
                json={"current_pin": "4321", "new_pin": "5678"},
            )
            assert cp_blk.status_code == 429

            with patch.object(settings, "AUTH_LINK_GUEST_FAIL_LIMIT", 3):
                for _ in range(3):
                    lk_bad = await c.post(
                        "/api/v1/customer/link-guest",
                        headers=customer_auth_headers,
                        json={"guest_token": f"bogus_{uuid.uuid4().hex}"},
                    )
                    assert lk_bad.status_code == 401
                lk_blk = await c.post(
                    "/api/v1/customer/link-guest",
                    headers=customer_auth_headers,
                    json={"guest_token": "anything"},
                )
                assert lk_blk.status_code == 429

            # 6. Concurrent guest flood respects limit atomically under gather
            await clear_all_rate_limits()
            with patch.object(settings, "AUTH_GUEST_IP_LIMIT", 5):
                resps = await asyncio.gather(*(c.post("/api/v1/auth/guest") for _ in range(10)))
                ok_cnt = sum(1 for r in resps if r.status_code == 200)
                blk_cnt = sum(1 for r in resps if r.status_code == 429)
                assert ok_cnt == 5 and blk_cnt == 5
    finally:
        await clear_all_rate_limits()


def test_bug_ind_007_no_sql_float_monetary_columns_and_ui_honest_demo_tax():
    """BUG-IND-007: No SQL Float column may be used for money, and UI/API must explicitly indicate demo-only tax."""
    monetary_cols = [
        Product.__table__.c.price,
        CartItem.__table__.c.unit_price,
        Order.__table__.c.subtotal,
        Order.__table__.c.tax_amount,
        Order.__table__.c.discount_amount,
        Order.__table__.c.total_amount,
        OrderItem.__table__.c.unit_price,
        OrderItem.__table__.c.total_price,
        Payment.__table__.c.amount,
        ProductPriceHistory.__table__.c.previous_price,
        ProductPriceHistory.__table__.c.new_price,
    ]
    for col in monetary_cols:
        assert not isinstance(col.type, Float), f"Monetary column {col.table.name}.{col.name} still uses SQL Float!"

    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "🧾 Tax Invoice & Receipt" not in index_html
    assert "Demo Tax" in index_html or "DEMO PAYMENT RECEIPT" in index_html
    # Odd-paisa CGST + SGST UI split must use integer-paise math so cGst + sGst == taxes exactly
    assert "cGstPaise" in index_html


@pytest.mark.asyncio
async def test_bug_ind_007_decimal_precision_boundaries_refunds_analytics_and_csv(admin_auth_headers, customer_auth_headers):
    """BUG-IND-007: Verify Decimal/paise rounding, discount boundary (50.00 vs 50.01), CSV half-up precision, refunds, and analytics agreement."""
    tag = uuid.uuid4().hex[:6]
    bc_50 = f"M50{tag.upper()}"
    bc_5001 = f"M51{tag.upper()}"
    bc_csv = f"MCSV{tag.upper()}"
    async with _client() as c:
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc_50, "name": "Boundary 50", "price": 50.0, "stock_qty": 10},
        )).status_code == 201
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc_5001, "name": "Boundary 50.01", "price": 50.01, "stock_qty": 10},
        )).status_code == 201

        # Subtotal 50.00 -> NO discount (0.0), 5% GST = 2.50 -> Total = 52.50
        o50 = (await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "defer_payment": False, "idempotency_key": f"m50_{tag}", "items": [{"product_barcode": bc_50, "product_name": "B50", "unit_price": 50.0, "quantity": 1}]},
        )).json()
        assert o50["subtotal"] == 50.0 and o50["discount_amount"] == 0.0 and o50["tax_amount"] == 2.5 and o50["total_amount"] == 52.5
        assert o50["is_tax_invoice"] is False

        # Subtotal 50.01 -> discount = 15.00, 5% GST = 2.50 -> Total = 37.51
        o51 = (await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "defer_payment": False, "idempotency_key": f"m51_{tag}", "items": [{"product_barcode": bc_5001, "product_name": "B51", "unit_price": 50.01, "quantity": 1}]},
        )).json()
        assert o51["subtotal"] == 50.01 and o51["discount_amount"] == 15.0 and o51["tax_amount"] == 2.5 and o51["total_amount"] == 37.51

        # CSV import 42.655 must round HALF_UP to 42.66 (never Python float banker round -> 42.65!)
        csv_body = f"barcode,name,price,stock_qty\n{bc_csv},HalfUp Item,42.655,5\n"
        imp = await c.post(
            "/api/v1/admin/products/import-csv",
            headers=admin_auth_headers,
            json={"csv_text": csv_body, "confirm_updates": True},
        )
        assert imp.status_code == 200, imp.text
        got = (await c.get(f"/api/v1/products?search={bc_csv}")).json()[0]
        assert got["price"] == 42.66

        # Refund order o50 -> analytics & profile agree cleanly
        assert (await c.post(f"/api/v1/admin/orders/{o50['order_number']}/refund", headers=admin_auth_headers)).status_code == 200
        ba = (await c.get("/api/v1/admin/business-analytics", headers=admin_auth_headers)).json()
        assert ba["real_payment_volume"] == 0.0
        assert ba["is_tax_invoice"] is False

        # Concurrent checkouts against exact Decimal SKU (42.655 -> 42.66) preserve consistent Payment & Order amounts
        bc_conc = f"CONC{tag.upper()}"
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc_conc, "name": "Concurrent Decimal Item", "price": 42.65, "stock_qty": 10},
        )).status_code == 201
        t1 = (await c.post("/api/v1/auth/guest")).json()["token"]
        t2 = (await c.post("/api/v1/auth/guest")).json()["token"]
        r1, r2 = await asyncio.gather(
            c.post(
                "/api/v1/orders",
                headers={"Authorization": f"Bearer {t1}"},
                json={"payment_method": "DEMO", "defer_payment": False, "idempotency_key": f"cm1_{tag}", "items": [{"product_barcode": bc_conc, "product_name": "C", "unit_price": 0.01, "quantity": 2}]},
            ),
            c.post(
                "/api/v1/orders",
                headers={"Authorization": f"Bearer {t2}"},
                json={"payment_method": "DEMO", "defer_payment": False, "idempotency_key": f"cm2_{tag}", "items": [{"product_barcode": bc_conc, "product_name": "C", "unit_price": 0.01, "quantity": 2}]},
            ),
        )
        assert r1.status_code == 201 and r2.status_code == 201
        for o in (r1.json(), r2.json()):
            assert o["subtotal"] == 85.3 and o["tax_amount"] == 4.27 and o["discount_amount"] == 15.0 and o["total_amount"] == 74.57
            pay_info = (await c.get(f"/api/v1/orders/{o['order_number']}/payment", headers={"Authorization": f"Bearer {t1 if o == r1.json() else t2}"})).json()
            assert pay_info["amount"] == 74.57


def test_bug_ind_007_historical_float_database_migration_preserves_records():
    """BUG-IND-007: Legacy SQLite tables using FLOAT monetary columns migrate safely to NUMERIC(12,2) without losing historical records."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    con = sqlite3.connect(db_path)
    con.executescript("""
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            barcode VARCHAR(64) UNIQUE NOT NULL,
            name VARCHAR(255) NOT NULL,
            price FLOAT NOT NULL,
            category VARCHAR(100) NOT NULL DEFAULT 'General',
            icon VARCHAR(32) NOT NULL DEFAULT '📦',
            stock_qty INTEGER NOT NULL DEFAULT 10,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO products (barcode, name, price, stock_qty) VALUES ('LEGPROD001', 'Legacy Price Tea', 42.65, 20);
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number VARCHAR(32) UNIQUE NOT NULL,
            customer_identifier VARCHAR(100) NOT NULL DEFAULT 'Guest',
            subtotal FLOAT NOT NULL,
            tax_amount FLOAT NOT NULL DEFAULT 0.0,
            discount_amount FLOAT NOT NULL DEFAULT 0.0,
            total_amount FLOAT NOT NULL,
            payment_status VARCHAR(32) NOT NULL DEFAULT 'PAID',
            payment_method VARCHAR(32) NOT NULL DEFAULT 'DEMO',
            is_verified_by_cashier BOOLEAN NOT NULL DEFAULT 1,
            qr_token TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO orders (order_number, customer_identifier, subtotal, tax_amount, discount_amount, total_amount, qr_token)
        VALUES ('FS-HIST01', 'Historical Buyer', 85.30, 4.27, 15.00, 74.57, 'FS-HIST01');
    """)
    con.commit()
    con.close()

    code = (
        "import asyncio, os; "
        f"os.environ['DATABASE_URL']='sqlite+aiosqlite:////{db_path.lstrip('/')}'; "
        "from app.db.init_db import init_db; "
        "asyncio.run(init_db())"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    con = sqlite3.connect(db_path)
    p_cols = {row[1]: str(row[2]).upper() for row in con.execute("PRAGMA table_info(products)").fetchall()}
    o_cols = {row[1]: str(row[2]).upper() for row in con.execute("PRAGMA table_info(orders)").fetchall()}
    p_row = con.execute("SELECT barcode, price FROM products WHERE barcode='LEGPROD001'").fetchone()
    o_row = con.execute("SELECT order_number, subtotal, tax_amount, discount_amount, total_amount FROM orders WHERE order_number='FS-HIST01'").fetchone()
    con.close()

    assert "NUMERIC" in p_cols["price"]
    assert "NUMERIC" in o_cols["total_amount"] and "NUMERIC" in o_cols["subtotal"]
    assert p_row == ("LEGPROD001", 42.65)
    assert o_row == ("FS-HIST01", 85.3, 4.27, 15.0, 74.57)


def test_legacy_duplicate_idempotency_migration_and_cycle_free_pg_ddl():
    """Legacy SQLite orders with duplicate idempotency_key migrate without losing rows, and PG DDL has no FK cycle."""
    import warnings
    from sqlalchemy import create_mock_engine
    from sqlalchemy.exc import SAWarning
    from app.models import Base

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", SAWarning)
        mock_pg = create_mock_engine("postgresql+asyncpg://", lambda *a, **k: None)
        Base.metadata.create_all(mock_pg)
    assert not [w for w in caught if "unresolvable cycles" in str(w.message)]

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        con = sqlite3.connect(db_path)
        con.executescript("""
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_number VARCHAR(32) UNIQUE NOT NULL,
                customer_identifier VARCHAR(100) NOT NULL DEFAULT 'Guest',
                idempotency_key VARCHAR(64) DEFAULT NULL,
                subtotal FLOAT NOT NULL,
                tax_amount FLOAT NOT NULL DEFAULT 0.0,
                discount_amount FLOAT NOT NULL DEFAULT 0.0,
                total_amount FLOAT NOT NULL,
                payment_status VARCHAR(32) NOT NULL DEFAULT 'PAID',
                payment_method VARCHAR(32) NOT NULL DEFAULT 'DEMO',
                is_verified_by_cashier BOOLEAN NOT NULL DEFAULT 1,
                qr_token TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO orders (order_number, customer_identifier, idempotency_key, subtotal, tax_amount, discount_amount, total_amount, qr_token)
            VALUES
              ('FS-DUP01', 'UserA', 'dup-key-1', 10.0, 0.5, 0.0, 10.5, 'FS-DUP01'),
              ('FS-DUP02', 'UserB', 'dup-key-1', 20.0, 1.0, 0.0, 21.0, 'FS-DUP02');
        """)
        con.commit()
        con.close()

        code = (
            "import asyncio, os; "
            f"os.environ['DATABASE_URL']='sqlite+aiosqlite:////{db_path.lstrip('/')}'; "
            "from app.db.init_db import init_db; "
            "asyncio.run(init_db()); asyncio.run(init_db())"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr

        con = sqlite3.connect(db_path)
        o_cols = {row[1]: str(row[2]).upper() for row in con.execute("PRAGMA table_info(orders)").fetchall()}
        count = con.execute("SELECT COUNT(*) FROM orders WHERE idempotency_key='dup-key-1'").fetchone()[0]
        idx_map = {row[1]: row[2] for row in con.execute("PRAGMA index_list(orders)").fetchall()}
        con.close()
        assert "NUMERIC" in o_cols["total_amount"]
        assert count == 2
        assert "ix_orders_idempotency_key" in idx_map and idx_map["ix_orders_idempotency_key"] == 0
    finally:
        if os.path.exists(db_path):
            os.unlink(db_path)

    # Ensure monetary SUM aggregates coalesce with Decimal/ZERO_MONEY, never float 0.0 (PG numeric typing)
    app_root = Path(__file__).resolve().parents[1] / "app"
    for py_file in app_root.rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "func.sum(Order.total_amount), 0.0" not in src, f"Float coalesce fallback in {py_file}"
