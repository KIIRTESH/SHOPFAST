import os
import shutil
import sqlite3
import tempfile
import uuid
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, settings
from app.db.init_db import init_db
from app.db.session import async_session_maker
from app.main import app
from app.models.order import Order
from app.models.product import Product
from app.models.user import User


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_s10_all_stage9_config_settings_are_defined_validated_and_enforced(admin_auth_headers, customer_auth_headers):
    # 1. Invalid negative/zero bounds rejected cleanly by Pydantic Settings
    for bad_kw in [
        {"STOCK_RESERVATION_MINUTES": 0},
        {"LOW_STOCK_THRESHOLD": -1},
        {"ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS": 0},
        {"STAFF_HEARTBEAT_TIMEOUT_SECONDS": 0},
        {"SHOPPING_SESSION_EXPIRE_MINUTES": 0},
    ]:
        with pytest.raises(ValidationError):
            Settings(**bad_kw)

    # 2. INITIAL_ADMIN_USERNAME & INITIAL_ADMIN_PIN provisioning when ALLOW_DEFAULT_CREDENTIALS=False
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        eng = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        with (
            patch("app.db.init_db.engine", eng),
            patch.object(settings, "ENVIRONMENT", "production"),
            patch.object(settings, "ALLOW_DEFAULT_CREDENTIALS", False),
            patch.object(settings, "INITIAL_ADMIN_USERNAME", "pilotlead"),
            patch.object(settings, "INITIAL_ADMIN_PIN", "Pilot@2026!"),
        ):
            await init_db()
            async with AsyncSession(eng) as s:
                adm = (await s.execute(select(User).where(User.username == "pilotlead"))).scalars().first()
                assert adm is not None and adm.role == "store_admin" and adm.is_active is True
                assert (await s.execute(select(User).where(User.username == "admin"))).scalars().first() is None
        await eng.dispose()
    finally:
        if os.path.exists(db_path):
            os.unlink(db_path)

    # 3. LOW_STOCK_THRESHOLD enforced consistently across /admin/products and /admin/business-analytics
    tag = uuid.uuid4().hex[:6]
    bc = f"S10T{uuid.uuid4().hex[:6].upper()}"
    async with _client() as c:
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc, "name": f"Threshold Item {tag}", "price": 45.0, "stock_qty": 12, "category": "General"},
        )).status_code == 201
        with patch.object(settings, "LOW_STOCK_THRESHOLD", 15):
            lp = (await c.get(f"/api/v1/admin/products?low_stock=true&search={bc}", headers=admin_auth_headers)).json()
            assert any(p["barcode"] == bc for p in lp)
            ba = (await c.get("/api/v1/admin/business-analytics", headers=admin_auth_headers)).json()
            assert any(i["barcode"] == bc for i in ba["inventory_alerts"]["items"])

    # 4. STOCK_RESERVATION_MINUTES + REQUIRE_EXPLICIT_STAFF_HEARTBEAT + STAFF_HEARTBEAT_TIMEOUT_SECONDS
    async with _client() as c:
        with patch.object(settings, "STOCK_RESERVATION_MINUTES", 22):
            o = await c.post(
                "/api/v1/orders",
                headers=customer_auth_headers,
                json={
                    "payment_method": "DEMO",
                    "defer_payment": True,
                    "idempotency_key": f"s10_res_{tag}",
                    "items": [{"product_barcode": bc, "product_name": "T", "unit_price": 45.0, "quantity": 1}],
                },
            )
            assert o.status_code == 201
            onum = o.json()["order_number"]
            async with async_session_maker() as db:
                row = (await db.execute(select(Order).where(Order.order_number == onum))).scalars().first()
                delta_min = (row.reservation_expires_at - row.stock_reserved_at).total_seconds() / 60.0
                assert 21.9 <= delta_min <= 22.1

        # With REQUIRE_EXPLICIT_STAFF_HEARTBEAT=True and stale heartbeats, counter becomes ineligible -> UNASSIGNED fallback
        with patch.object(settings, "REQUIRE_EXPLICIT_STAFF_HEARTBEAT", True), patch.object(settings, "STAFF_HEARTBEAT_TIMEOUT_SECONDS", 1):
            async with async_session_maker() as db:
                for u in (await db.execute(select(User).where(User.role.in_(["admin", "staff"])))).scalars().all():
                    u.last_seen_at = None
                await db.commit()
            pay = await c.post(
                f"/api/v1/orders/{onum}/pay",
                headers=customer_auth_headers,
                json={"payment_method": "DEMO", "idempotency_key": f"s10_pay_{tag}"},
            )
            assert pay.status_code == 200
            assert pay.json()["order"]["assigned_counter_number"] == "UNASSIGNED"
            # Clean up refunded order so shared DB pool stays healthy
            assert (await c.post(f"/api/v1/admin/orders/{onum}/refund", headers=admin_auth_headers)).status_code == 200


@pytest.mark.asyncio
async def test_s10_cart_order_payment_tax_and_rounding_consistency(customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        sess = (await c.get("/api/v1/customer/sessions/current", headers=customer_auth_headers)).json()
        cid = sess["cart_id"]
        # Add 2 units of 25.00 + 1 unit of 56.00 -> subtotal 106.00 (>50 discount 15.00, 5% GST 5.30, grand 96.30)
        assert (await c.post(f"/api/v1/carts/{cid}/items", headers=customer_auth_headers, json={"barcode": "8901719128608", "quantity": 2})).status_code == 200
        cart = (await c.post(f"/api/v1/carts/{cid}/items", headers=customer_auth_headers, json={"barcode": "8901058003765", "quantity": 1})).json()
        assert cart["subtotal"] == 106.0
        assert cart["tax_amount"] == 5.3
        assert cart["discount_amount"] == 15.0
        assert cart["total_amount"] == 96.3

        # Attempt client-side price tampering in order payload -> backend ignores unit_price=0.01!
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "cart_id": cid,
                "payment_method": "DEMO",
                "defer_payment": True,
                "preferred_counter": "04",
                "idempotency_key": f"s10_tax_{tag}",
                "items": [
                    {"product_barcode": "8901719128608", "product_name": "Fake", "unit_price": 0.01, "quantity": 2},
                    {"product_barcode": "8901058003765", "product_name": "Fake2", "unit_price": 0.01, "quantity": 1},
                ],
            },
        )
        assert ord_res.status_code == 201
        o = ord_res.json()
        assert o["subtotal"] == 106.0 and o["tax_amount"] == 5.3 and o["discount_amount"] == 15.0 and o["total_amount"] == 96.3

        pay_res = await c.post(
            f"/api/v1/orders/{o['order_number']}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s10_taxp_{tag}"},
        )
        assert pay_res.status_code == 200
        assert pay_res.json()["payment"]["amount"] == 96.3
        # Clean up refunded order
        async with _client() as c2:
            adm = (await c2.post("/api/v1/auth/login", json={"username": "admin", "pin": "1234", "portal": "admin"})).json()["token"]
            assert (await c2.post(f"/api/v1/admin/orders/{o['order_number']}/refund", headers={"Authorization": f"Bearer {adm}"})).status_code == 200


@pytest.mark.asyncio
async def test_s10_isolated_sqlite_backup_and_restore_consistency():
    """Real SQLite file backup + separate DB restore verification (PostgreSQL pg_dump remains NOT TESTED locally)."""
    with tempfile.TemporaryDirectory() as td:
        src_db = os.path.join(td, "source_staging.db")
        bak_sql = os.path.join(td, "backup.sql")
        dst_db = os.path.join(td, "restored_staging.db")

        eng_src = create_async_engine(f"sqlite+aiosqlite:///{src_db}")
        with patch("app.db.init_db.engine", eng_src):
            await init_db()
            async with AsyncSession(eng_src) as s:
                p = (await s.execute(select(Product).where(Product.barcode == "8901719128608"))).scalars().first()
                p.stock_qty = 88
                await s.commit()
        await eng_src.dispose()

        # Generate logical SQL dump using Python sqlite3.iterdump() and restore into a separate DB
        con_src = sqlite3.connect(src_db)
        with open(bak_sql, "w", encoding="utf-8") as f:
            for line in con_src.iterdump():
                f.write(f"{line}\n")
        src_counts = {
            t: con_src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("users", "products", "counters")
        }
        con_src.close()
        assert os.path.getsize(bak_sql) > 1000

        con_dst = sqlite3.connect(dst_db)
        con_dst.executescript(open(bak_sql, encoding="utf-8").read())
        fk_errors = con_dst.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_errors == []
        for t, expected_n in src_counts.items():
            assert con_dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == expected_n
        restored_qty = con_dst.execute("SELECT stock_qty FROM products WHERE barcode='8901719128608'").fetchone()[0]
        assert restored_qty == 88
        con_dst.close()
